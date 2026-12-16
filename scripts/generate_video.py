#!/usr/bin/env python3
"""
欣晨工業 — 智慧製造 10-13 分鐘深度解析長片自動發布（FB + YouTube）
流程：Claude 生成第一性原理腳本 → OpenAI TTS 旁白配音 → Pillow 繪製畫面
      → FFmpeg 逐段合成（Ken Burns 效果）→ 串接 → 上傳 Facebook + YouTube
"""

import os, sys, json, base64, re, subprocess, tempfile, textwrap, math, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import topics
import diagrams
import editorial

import anthropic
import requests
from PIL import Image, ImageDraw, ImageFont, ImageChops
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request as GoogleRequest

# ── 設計常數 ────────────────────────────────────────────────────────────────
W, H       = 1920, 1080            # 16:9 長片格式
BG         = (10,  13,  21)        # 深底色
SURFACE    = (16,  24,  48)        # 稍亮底色（slide body）
ACCENT     = (26,  63, 152)        # 欣晨藍
ACCENT_LT  = (90, 140, 230)        # 淺藍（強調文字）
WHITE      = (240, 244, 248)
GRAY       = (138, 155, 174)
DARK_GRAY  = (55,  70,  90)

VIDEO_FPS  = 30
CLIP_FADE  = 0.4    # 每段片頭尾淡入淡出秒數
ZOOM_END   = 1.04   # 每段緩慢放大至 104%（Ken Burns 效果）
                    # 放大是置中裁切：1.08 會把 80px 版面邊距吃到剩約 10px，
                    # 文字幾乎貼邊、還可能被平台 UI 蓋住；1.04 可保留約 45px。
DIALOGUE_GAP = 0.25 # 雙主持人對話間停頓秒數
TTS_RETRIES  = 4    # 單句配音失敗重試次數
TTS_BACKOFF  = 3    # 重試退避基數（秒）
SCRIPT_RETRIES = 3  # 腳本生成/驗證失敗重試次數
SCRIPT_MODEL = os.environ.get("SCRIPT_MODEL", "claude-opus-5-5")
# 翻譯是機械性工作，不需要最強模型；用 Haiku 每支約 $0.05
TRANSLATE_MODEL = os.environ.get("TRANSLATE_MODEL", "claude-haiku-4-5")
# 2026-11 起取消日文字幕，只留英文。要恢復就把預設值改回 "en,ja"。
SUBTITLE_LANGS = [x for x in os.environ.get("SUBTITLE_LANGS", "en").split(",") if x]
# 上傳測試模式：YouTube 以不公開狀態上傳、跳過 Facebook。
# 用來驗證上傳與字幕 API 這條鏈路，而不讓任何東西公開。
UPLOAD_TEST = os.environ.get("UPLOAD_TEST", "false").lower() == "true"

# 三個據點的公開網址。每則貼文都互相指向，讓搜尋引擎與 LLM 把官網、
# YouTube、Facebook 歸成同一個實體。
# 注意：Facebook 這裡用的是「公開網址的 ID」，與 API 發文用的 FB_PAGE_ID
# 不同——同一個粉專在新版粉絲專頁體驗下有兩組 ID。
# ── 發布時間 ──────────────────────────────────────────────────────────
# 每 10 天一集（使用者 2026-12-15 指定），上午 10:00（台灣時間）上線，第一集 2026-12-23。
# 不靠 GitHub 排程在那個時間點執行：實測排程會延遲 5.5–16 小時。
# 改為提前兩天產生並上傳，交給 YouTube（publishAt）與 Facebook
# （scheduled_publish_time）在指定時間自行發布，時間才會準。
# 工作流程每天跑，由 schedule_gate.py 判斷今天是不是製作日。
TW_TZ          = timezone(timedelta(hours=8))
PUBLISH_ANCHOR = datetime(2026, 12, 23, 10, 0, tzinfo=TW_TZ)   # 週期起點
PUBLISH_PERIOD_DAYS = int(os.environ.get("PUBLISH_PERIOD_DAYS", "10"))
PUBLISH_LEAD_DAYS   = 2      # 發布前幾天產生
PUBLISH_HOUR    = 10
PUBLISH_NOW     = os.environ.get("PUBLISH_NOW", "false").lower() == "true"


def next_publish_time(now=None):
    """下一個發布時間（從 2026-12-23 10:00 起每 10 天）；離現在不到 30 分鐘就順延一期

    Facebook 要求排程時間至少在 10 分鐘之後，再留些上傳與處理的餘裕。
    """
    now = now or datetime.now(TW_TZ)
    period = timedelta(days=PUBLISH_PERIOD_DAYS)
    k = max(0, math.ceil((now + timedelta(minutes=30) - PUBLISH_ANCHOR) / period))
    return PUBLISH_ANCHOR + k * period


SITE_URL       = "https://www.hsinchan.com"
FB_PAGE_URL    = "https://www.facebook.com/profile.php?id=100069099361989"
YT_CHANNEL_URL = "https://www.youtube.com/@欣晨工業有限公司"
# captions.insert 需要 force-ssl，比單純上傳影片的權限更大
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
             "https://www.googleapis.com/auth/youtube.force-ssl"]
# 選題步驟已經查過近兩週的新聞並把來源傳進腳本提示，腳本階段只需補查細節。
# 每次搜尋結果都會被寫入快取並在之後每一步重讀，6 → 4 次約省 US$0.1／集
WEB_SEARCH_MAX_USES = int(os.environ.get("WEB_SEARCH_MAX_USES", "4"))
# 單次執行的 Anthropic 花費上限：腳本不合格會整支重寫（每次約 US$1.3），
# 連續重寫最多可能燒到 US$4–5。超過上限就停止重試、開 issue 通知
# 選題約 0.5＋腳本約 1.3＋總編輯審稿約 0.8＝約 2.6；上限 4 容得下一次重寫
RUN_BUDGET_USD = float(os.environ.get("RUN_BUDGET_USD", "4.0"))

# ── 片長控制（目標 10-13 分鐘）──────────────────────────────────────────────
TARGET_MIN_SEC = 10 * 60      # 成片下限
TARGET_MAX_SEC = 15 * 60      # 成片上限
TARGET_MID_SEC = 12.5 * 60    # 微調時瞄準的中心值
# 腳本階段的粗估語速（字/秒）。只用來決定「要不要請 Claude 重寫」，
# 真正的片長微調是依據配音後量到的實際秒數，所以這個常數不準也不會失準。
CHARS_PER_SEC  = 4.3   # Azure／edge-tts 實測
# 各配音來源的實測語速（字/秒）。2026-12-15 gpt-4o-mini-tts cedar/marin 實測 4.08，
# 用 Azure 的 4.3 粗估會少算約 5%，那次成片 15.5 分鐘超出上限。
CHARS_PER_SEC_BY = {"openai": 3.9, "azure": 4.3, "edge": 4.3}   # echo/coral 對談語氣：同一份腳本比 cedar/marin 慢約 5%
SCRIPT_EST_MIN = 9.5 * 60     # 粗估低於此值就請 Claude 加長
SCRIPT_EST_MAX = 15.5 * 60    # 粗估高於此值才重寫。估算誤差約 ±10%，
                              # 卡太緊會讓邊界值白白重跑一次最貴的呼叫
MAX_RATE_ADJ   = 15           # 語速調整上限 ±15%（再多就不自然）
# Azure 配音時，腳本只是略長（粗估 15.5 分鐘以上）就把語速調快最多 6%
# 壓回 15 分鐘內，而不是花約 US$1.3 整支重生。6% 聽感上幾乎察覺不到。
# 用 Azure 實測過粗估值：同一份腳本粗估 340.7 秒、實際 340.3 秒。
MAX_SPEEDUP_PCT = 6
SPEECH_RATE_PCT = 0           # 本集實際採用的加速百分比，由 main 決定

# tts-1-hd 比 tts-1 貴一倍，但整支影片也只差約 $0.04，為成片品質值得
# 配音來源，依序嘗試：
#   azure  —— 微軟 Azure 語音服務官方 API。與 edge-tts 是同一組台灣中文語音
#             （雲哲、曉臻），但走正式端點、有服務保證。免費層每月 50 萬字元，
#             每週一集約 4 千字元，用量不到 5%。需設定 AZURE_SPEECH_KEY / REGION。
#   edge   —— 同一組語音的非官方免費端點。2026-11 實測大量拒絕請求
#             （連續請求成功率約 1/4，與內容無關），只作為次要選項。
#   openai —— 端點穩定，但聲線是英語母語，唸中文有外國腔，最後備援。
# 由 preflight 探測一次後決定整支影片的來源，避免同一支影片混用兩種聲線。
# 去掉頭尾空白：從終端機貼上或剪貼簿導入時，常夾帶看不見的換行，
# 放進 HTTP 標頭會直接被拒絕
AZURE_SPEECH_KEY    = os.environ.get("AZURE_SPEECH_KEY", "").strip()
AZURE_SPEECH_REGION = os.environ.get("AZURE_SPEECH_REGION", "").strip()
# 主要配音：OpenAI gpt-4o-mini-tts。2026-12-16 使用者第二輪試聽後改選男聲 echo、女聲 coral，
# 語氣改為「自然對談」（上一輪的紀錄片旁白指示聽起來像播音員）；Azure 與 edge-tts 為備援
TTS_PROVIDER = os.environ.get("TTS_PROVIDER", "openai")
TTS_MODEL = os.environ.get("TTS_MODEL", "gpt-4o-mini-tts")
TTS_SPEED = float(os.environ.get("TTS_SPEED", "1.0"))
_TW_VOICES = {"A": os.environ.get("HOST_A_VOICE", "zh-TW-YunJheNeural"),
              "B": os.environ.get("HOST_B_VOICE", "zh-TW-HsiaoChenNeural")}
VOICES = {
    "azure":  dict(_TW_VOICES),
    "edge":   dict(_TW_VOICES),
    "openai": {"A": os.environ.get("OPENAI_VOICE_A", "echo"), "B": os.environ.get("OPENAI_VOICE_B", "coral")},
}
HOST_VOICES = dict(VOICES[TTS_PROVIDER if TTS_PROVIDER in VOICES else "edge"])
# preflight 探測後填入，整支影片共用同一個來源
ACTIVE_TTS = {"provider": TTS_PROVIDER if TTS_PROVIDER in VOICES else "edge"}
HOST_LABELS = {"A": "主持人 A", "B": "主持人 B"}

ICON_KEYS = ["gear", "sensor", "chip", "heat", "data", "network",
             "check", "warning", "cycle", "robot", "idea", "factory"]

for _n, _v in (("BG", BG), ("ACCENT", ACCENT), ("ACCENT_LT", ACCENT_LT),
               ("WHITE", WHITE), ("GRAY", GRAY), ("DARK_GRAY", DARK_GRAY)):
    setattr(diagrams, _n, _v)      # 品牌色單一來源，避免兩邊不同步

DISPLAY_FONT = None   # 標題字型，main() 啟動時載入

GLOW_SIZE  = 1100                  # 左上角光暈直徑
GLOW_PEAK  = 70                    # 光暈中心最大不透明度（0-255）

# ── 圖文素材 ────────────────────────────────────────────────────────────────
# workflow 以 working-directory: scripts 執行，所以用檔案位置回推 repo 根目錄
PHOTO_DIR = Path(__file__).resolve().parent.parent / "photo"
# kind=photo 直接做暗化藍調處理；kind=cad 是綠幕 CAD 圖，去背後轉成藍色線框
ASSETS = {
    "ev_line":  {"file": "ev-factory.webp",     "kind": "photo", "desc": "電動車產線：機械手臂與電池裝配"},
    "semi_fab": {"file": "semi-factory.webp",   "kind": "photo", "desc": "半導體無塵室：晶圓與製程監控"},
    "kaizen":   {"file": "kaizen-factory.webp", "kind": "photo", "desc": "豐田改善看板：TPS 精實現場"},
    "station":  {"file": "ST01.webp",           "kind": "cad",   "desc": "自動化工作站設計圖"},
    "gripper":  {"file": "Robot夾具.webp",       "kind": "cad",   "desc": "機械手臂夾具設計圖"},
}
ASSET_KEYS = list(ASSETS)

# ── AI 生圖（依每個 beat 的內容生成專屬畫面）────────────────────────────────
IMAGE_MODEL   = os.environ.get("IMAGE_MODEL", "gpt-image-2")
# low 便宜但畫質撐不起成片，high 每支要 $4+；medium 是這個用途的合理點
IMAGE_QUALITY = os.environ.get("IMAGE_QUALITY", "low")
IMAGE_RETRIES = 3
# gpt-image-2 只支援 1024x1024 / 1024x1536 / 1536x1024，
# 版位需要的 16:9 與 4:5 由繪圖層滿版裁切補足
IMAGE_SIZES = {"16:9": "1536x1024", "4:5": "1024x1536"}
# 全片共用的風格指令：生圖最大的風險是每張調性不一，整支影片會散掉
IMAGE_STYLE = (
    "Cinematic photographic style, dark moody industrial setting, near-black background, "
    "deep blue color grading with a single cool blue accent light, high contrast, "
    "shallow depth of field, no text, no words, no letters, no logos, no watermarks, "
    "photorealistic, shot on a full-frame camera, 35mm lens."
)
_asset_cache = {}

SERIES_NAME_ZH = "第一性原理拆解智慧製造"
SERIES_NAME_EN = "FIRST PRINCIPLES OF SMART MFG"

# 影片版面：editorial＝雜誌白（2026-12-15 使用者選定）；dark＝原本的深色版面
VIDEO_STYLE = os.environ.get("VIDEO_STYLE", "editorial")
# 直式短片的配色，隨版面切換
SC = (editorial.SHORT_COLORS if VIDEO_STYLE == "editorial" else
      {"bg": BG, "text": WHITE, "muted": GRAY, "accent": ACCENT_LT, "dot_off": DARK_GRAY, "bar": ACCENT})

# ── 字型 ────────────────────────────────────────────────────────────────────
def load_fonts():
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKtc-Bold.otf",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "C:/Windows/Fonts/msjhbd.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    candidates_reg = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKtc-Regular.otf",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "C:/Windows/Fonts/msjh.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    bold_path = next((p for p in candidates if Path(p).exists()), None)
    reg_path  = next((p for p in candidates_reg if Path(p).exists()), None)
    if not bold_path:
        raise FileNotFoundError("找不到 CJK 字型，請確認已安裝 fonts-noto-cjk")
    return bold_path, reg_path or bold_path


def load_display_font(fallback_bold):
    """標題用的第二套字型（思源宋體）

    標題和內文若是同一套字的不同粗細，只有粗細差、沒有個性差，
    看起來就像系統預設。襯線標題配無襯線內文才是真正的字型搭配。
    字型由 workflow 下載到 scripts/fonts/；抓不到就退回原本的黑體，
    不讓字型問題害整支影片失敗。
    """
    here = Path(__file__).resolve().parent
    for p in (here / "fonts" / "NotoSerifTC-Bold.otf",
              Path("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"),
              Path("/usr/share/fonts/opentype/noto/NotoSerifCJKtc-Bold.otf")):
        if p.exists():
            return str(p)
    print("   ⚠️  找不到標題字型，改用黑體（視覺層次會較弱）")
    return fallback_bold

# ── 文字換行 ─────────────────────────────────────────────────────────────────
def wrap_text(draw, text, font, max_width):
    """依像素寬度換行（支援中文）"""
    lines, current = [], ""
    for char in text:
        test = current + char
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] > max_width and current:
            lines.append(current)
            current = char
        else:
            current = test
    if current:
        lines.append(current)
    return lines

def draw_wrapped(draw, text, font, x, y, max_width, fill, line_spacing=1.35, dry=False):
    """畫出換行文字並回傳結束的 y；dry=True 只量高度不落筆（用於版面置中計算）"""
    lines = wrap_text(draw, text, font, max_width)
    cy = y
    for line in lines:
        if not dry:
            draw.text((x, cy), line, font=font, fill=fill)
        bbox = draw.textbbox((0, 0), line, font=font)
        cy += int((bbox[3] - bbox[1]) * line_spacing)
    return cy

# ── 繪製函數 ─────────────────────────────────────────────────────────────────
def generate_beat_image(prompt, aspect, out_path):
    """依該段台詞的畫面描述生成一張圖；失敗回傳 None，交由本地素材接手"""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None

    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    full_prompt = "\n\n".join([prompt.strip(), IMAGE_STYLE])
    last_err = None
    for attempt in range(1, IMAGE_RETRIES + 1):
        try:
            resp = client.images.generate(
                model=IMAGE_MODEL,
                prompt=full_prompt,
                size=IMAGE_SIZES.get(aspect, "1024x1024"),
                quality=IMAGE_QUALITY,
                n=1,
            )
            b64 = resp.data[0].b64_json
            if b64:
                Path(out_path).write_bytes(base64.b64decode(b64))
                return out_path
            last_err = "回應中沒有影像資料"
        except Exception as e:                      # noqa: BLE001
            last_err = e
        if attempt < IMAGE_RETRIES:
            time.sleep(2 * attempt)
    print(f"   ⚠️  生圖失敗，改用本地素材：{last_err}")
    return None

def load_generated_image(path):
    """生成圖也要壓暗偏藍，才能和整體深色設計同調"""
    src = Image.open(path).convert("RGB")
    tinted = _tint_by_luminance(src, (6, 9, 18), (120, 165, 225), 120)
    out = Image.blend(src, tinted, 0.30).convert("RGBA")
    return Image.blend(Image.new("RGB", src.size, BG).convert("RGBA"), out, 0.93)

def _chroma_key_alpha(img):
    """綠幕去背：綠底從飽和綠一路褪成近白，固定門檻會漏，改用綠偏移判定

    背景條件 g > r+6 且 g > b-2；CAD 模型本身是中性灰（g-r≈0）故不會被誤殺。
    """
    r, g, b = img.split()
    is_greener_than_red  = ImageChops.subtract(g, r).point(lambda v: 255 if v > 6 else 0)
    is_not_bluer_than_g  = ImageChops.subtract(b, g).point(lambda v: 255 if v < 2 else 0)
    background = ImageChops.multiply(is_greener_than_red, is_not_bluer_than_g)
    return ImageChops.invert(background)

def _tint_by_luminance(img, shadow_rgb, light_rgb, lift):
    """依灰階把圖重新上色成品牌藍調

    輸出顏色只跟亮度有關，所以可以直接對灰階圖做 LUT，不需要 numpy。
    """
    lum = img.convert("L")
    channels = []
    for c in range(3):
        lut = [
            max(0, min(255, int(
                shadow_rgb[c] + (light_rgb[c] - shadow_rgb[c]) * (1 - v / 255) * 1.5 + (v / 255) * lift
            )))
            for v in range(256)
        ]
        channels.append(lum.point(lut))
    return Image.merge("RGB", channels)

def load_asset(key):
    """載入並處理素材，回傳 RGBA（結果快取，一支影片會重複用到同一張）"""
    if key in _asset_cache:
        return _asset_cache[key]
    meta = ASSETS.get(key) or ASSETS[ASSET_KEYS[0]]
    src  = Image.open(PHOTO_DIR / meta["file"]).convert("RGB")

    if meta["kind"] == "cad":
        alpha = _chroma_key_alpha(src)
        tinted = _tint_by_luminance(src, BG, ACCENT_LT, 70)
        out = Image.merge("RGBA", (*tinted.split(), alpha))
        out = out.crop(out.getbbox())           # 裁掉去背後周圍的空白
    else:
        # 實拍照壓暗並偏藍，讓文字與品牌色仍是畫面主角
        tinted = _tint_by_luminance(src, (6, 9, 18), (120, 165, 225), 120)
        out = Image.blend(src, tinted, 0.55).convert("RGBA")
        out = Image.blend(Image.new("RGB", src.size, BG).convert("RGBA"), out, 0.78)

    _asset_cache[key] = out
    return out

def _edge_fade_mask(size, fade_px):
    """左緣淡出遮罩

    淡出太短太陡會在照片左緣留下一道看得見的垂直接縫。
    用較長的過渡距離搭配平滑曲線（smoothstep），兩端斜率為零，
    才不會在淡出起點與終點各留下一條可辨識的邊。
    """
    w, h = size
    mask = Image.new("L", (w, h), 255)
    md = ImageDraw.Draw(mask)
    span = min(fade_px, w)
    for x in range(span):
        t = x / span
        md.line([(x, 0), (x, h)], fill=int(255 * (t * t * (3 - 2 * t))))
    return mask

def _resolve_visual(key, image_path):
    """優先用當集生成的圖，沒有就退回 repo 內的本地素材"""
    if image_path and Path(image_path).exists():
        return load_generated_image(image_path), "photo"
    return load_asset(key), ASSETS.get(key, {}).get("kind", "photo")

def draw_asset_panel(img, key, x0, fade_px=440, image_path=None):
    """把素材鋪在畫面右側：實拍／生成圖做滿版裁切並左緣淡出，CAD 置中擺放"""
    asset, kind = _resolve_visual(key, image_path)
    pw, ph = W - x0, H
    if kind == "cad":
        fitted = asset.copy()
        fitted.thumbnail((int(pw * 0.82), int(ph * 0.62)), Image.LANCZOS)
        px = x0 + (pw - fitted.width) // 2
        py = (ph - fitted.height) // 2
        img.paste(fitted, (px, py), fitted)
        return

    scale = max(pw / asset.width, ph / asset.height)
    fitted = asset.resize((max(int(asset.width * scale), pw), max(int(asset.height * scale), ph)), Image.LANCZOS)
    left = (fitted.width - pw) // 2
    top  = (fitted.height - ph) // 2
    fitted = fitted.crop((left, top, left + pw, top + ph)).convert("RGB")
    img.paste(fitted, (x0, 0), _edge_fade_mask((pw, ph), fade_px))

def draw_hero_photo(img, key, image_path=None):
    """開場滿版主視覺：照片鋪滿，由左至右漸亮，左半壓暗保證大標可讀"""
    asset, _ = _resolve_visual(key, image_path)
    scale = max(W / asset.width, H / asset.height)
    fitted = asset.resize((max(int(asset.width * scale), W), max(int(asset.height * scale), H)), Image.LANCZOS)
    left = (fitted.width - W) // 2
    top  = (fitted.height - H) // 2
    fitted = fitted.crop((left, top, left + W, top + H)).convert("RGB")

    mask = Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    for x in range(W):
        t = x / W
        md.line([(x, 0), (x, H)], fill=int(235 * max(t - 0.18, 0) ** 1.4))
    img.paste(fitted, (0, 0), mask)

def _radial_glow_mask(size, peak_alpha):
    """產生中心亮、邊緣全透明的圓形遮罩（左上角光暈用）"""
    small = 128
    mask  = Image.new("L", (small, small), 0)
    md    = ImageDraw.Draw(mask)
    for i in range(small // 2, 0, -1):
        t = 1 - i / (small / 2)          # 0=邊緣 1=中心
        md.ellipse([small/2 - i, small/2 - i, small/2 + i, small/2 + i],
                   fill=int(peak_alpha * (t ** 2)))
    mask = mask.resize((size, size), Image.BICUBIC)
    # 只取左上 1/4 貼在畫布原點，光暈自然從角落散出
    full = Image.new("L", (W, H), 0)
    full.paste(mask, (-size // 2, -size // 2))
    return full

def draw_bg_gradient(img):
    """畫深色漸層底色"""
    draw = ImageDraw.Draw(img)
    for y in range(H):
        ratio = y / H
        r = int(BG[0] + (SURFACE[0] - BG[0]) * ratio)
        g = int(BG[1] + (SURFACE[1] - BG[1]) * ratio)
        b = int(BG[2] + (SURFACE[2] - BG[2]) * ratio)
        draw.line([(0, y), (W, y)], fill=(r, g, b))
    # 左上裝飾光暈（真正的柔邊徑向漸層：小尺寸遮罩放大後合成，避免硬邊色塊蓋住文字）
    img.paste(Image.new("RGB", img.size, ACCENT), (0, 0), _radial_glow_mask(GLOW_SIZE, GLOW_PEAK))

def draw_accent_line(draw, y, width=120):
    """左側藍色裝飾線"""
    draw.rectangle([80, y, 80 + width, y + 5], fill=ACCENT_LT)

def draw_logo_watermark(draw, font_small, right_edge=None):
    """品牌浮水印：靠左對齊 80px 邊距，與左上角系列標上下呼應成一個框架"""
    draw.text((80, H - 72), "欣晨工業 HSIN-CHAN INDUSTRIAL", font=font_small, fill=DARK_GRAY)

_MI_DIR = Path(__file__).resolve().parent / "fonts"
_MI_FONT = _MI_DIR / "MaterialSymbolsOutlined.ttf"
_MI_CODES = {}
if (_MI_DIR / "MaterialSymbolsOutlined.codepoints").exists() and _MI_FONT.exists():
    for _ln in (_MI_DIR / "MaterialSymbolsOutlined.codepoints").read_text(encoding="utf-8").splitlines():
        _k, _, _v = _ln.partition(" ")
        if _v:
            _MI_CODES[_k] = chr(int(_v, 16))

# 給編劇挑的圖示（Google Material Symbols 名稱）：依未來產業與智慧製造常見概念挑選，
# 實際可用的以下載到的字型為準
ICON_CHOICES = [n for n in (
    "precision_manufacturing", "smart_toy", "engineering", "handyman", "build", "construction", "settings",
    "conveyor_belt", "forklift", "factory", "warehouse", "inventory_2", "local_shipping",
    "drone", "flight", "satellite_alt", "rocket_launch", "public",
    "dns", "memory", "developer_board", "lan", "hub", "cloud", "storage", "router", "cable",
    "electrical_services", "bolt", "power", "battery_charging_full", "electric_car", "ev_station",
    "thermostat", "mode_heat", "heat", "local_fire_department", "ac_unit", "water_drop", "mode_fan", "airwave",
    "energy_savings_leaf", "solar_power", "wind_power", "propane", "science", "biotech",
    "sensors", "straighten", "speed", "query_stats", "monitoring", "analytics", "insights", "troubleshoot",
    "visibility", "photo_camera", "center_focus_strong", "verified", "check_circle", "error", "warning",
    "schedule", "timer", "hourglass_empty", "payments", "savings", "trending_down", "trending_up",
    "sync", "autorenew", "route", "account_tree", "schema", "layers", "compare_arrows", "delete",
    "content_cut", "filter_alt", "help", "lightbulb", "psychology", "school", "groups", "person",
    "medical_services", "health_and_safety", "view_in_ar", "deployed_code", "category", "hardware",
    "architecture", "design_services", "recycling", "eco", "data_usage", "database", "rule", "task_alt",
) if not _MI_CODES or n in _MI_CODES]


def draw_icon(draw, key, cx, cy, r, color=ACCENT_LT):
    """畫圖示：有 Material Symbols 字型就用貼合內容的圖示，否則退回幾何圖形"""
    glyph = _MI_CODES.get(str(key or ""))
    if glyph:
        f = ImageFont.truetype(str(_MI_FONT), max(int(r * 1.9), 12))
        bb = draw.textbbox((0, 0), glyph, font=f)
        draw.text((cx - (bb[0] + bb[2]) / 2, cy - (bb[1] + bb[3]) / 2), glyph, font=f, fill=color)
        return
    lw = max(int(r * 0.09), 3)
    if key == "gear":
        draw.ellipse([cx-r*0.55, cy-r*0.55, cx+r*0.55, cy+r*0.55], outline=color, width=lw)
        for i in range(8):
            ang = i * math.pi / 4
            draw.line([cx+math.cos(ang)*r*0.55, cy+math.sin(ang)*r*0.55,
                       cx+math.cos(ang)*r,      cy+math.sin(ang)*r], fill=color, width=lw)
        draw.ellipse([cx-r*0.2, cy-r*0.2, cx+r*0.2, cy+r*0.2], outline=color, width=lw)
    elif key == "sensor":
        draw.line([cx-r, cy, cx+r, cy], fill=color, width=lw)
        for i, amp in enumerate([0.3, 0.7, 1.0, 0.5, 0.8]):
            x = cx - r*0.8 + i * r*0.4
            draw.line([x, cy, x, cy - r*0.8*amp], fill=color, width=lw)
    elif key == "chip":
        draw.rectangle([cx-r*0.5, cy-r*0.5, cx+r*0.5, cy+r*0.5], outline=color, width=lw)
        for i in range(3):
            off = -r*0.3 + i*r*0.3
            draw.line([cx-r*0.5, cy+off, cx-r*0.85, cy+off], fill=color, width=lw)
            draw.line([cx+r*0.5, cy+off, cx+r*0.85, cy+off], fill=color, width=lw)
            draw.line([cx+off, cy-r*0.5, cx+off, cy-r*0.85], fill=color, width=lw)
            draw.line([cx+off, cy+r*0.5, cx+off, cy+r*0.85], fill=color, width=lw)
    elif key == "heat":
        draw.polygon([(cx, cy-r), (cx+r*0.4, cy-r*0.2), (cx+r*0.25, cy),
                      (cx+r*0.5, cy+r*0.6), (cx, cy+r), (cx-r*0.5, cy+r*0.6),
                      (cx-r*0.25, cy), (cx-r*0.4, cy-r*0.2)], outline=color, width=lw)
    elif key == "data":
        for i, h in enumerate([0.4, 0.7, 1.0, 0.55]):
            x = cx - r*0.75 + i*r*0.4
            draw.rectangle([x, cy+r*0.6 - r*1.2*h, x+r*0.3, cy+r*0.6], outline=color, width=lw)
    elif key == "network":
        pts = [(cx, cy-r*0.8), (cx-r*0.8, cy+r*0.5), (cx+r*0.8, cy+r*0.5)]
        draw.line([pts[0], pts[1]], fill=color, width=lw)
        draw.line([pts[1], pts[2]], fill=color, width=lw)
        draw.line([pts[2], pts[0]], fill=color, width=lw)
        for x, y in pts:
            draw.ellipse([x-r*0.14, y-r*0.14, x+r*0.14, y+r*0.14], fill=BG, outline=color, width=lw)
    elif key == "check":
        draw.ellipse([cx-r*0.8, cy-r*0.8, cx+r*0.8, cy+r*0.8], outline=color, width=lw)
        draw.line([cx-r*0.35, cy, cx-r*0.05, cy+r*0.35], fill=color, width=lw)
        draw.line([cx-r*0.05, cy+r*0.35, cx+r*0.45, cy-r*0.35], fill=color, width=lw)
    elif key == "warning":
        draw.polygon([(cx, cy-r), (cx+r*0.85, cy+r*0.7), (cx-r*0.85, cy+r*0.7)], outline=color, width=lw)
        draw.line([cx, cy-r*0.3, cx, cy+r*0.15], fill=color, width=lw)
        draw.ellipse([cx-lw, cy+r*0.35-lw, cx+lw, cy+r*0.35+lw], fill=color)
    elif key == "cycle":
        draw.arc([cx-r*0.8, cy-r*0.8, cx+r*0.8, cy+r*0.8], 30, 300, fill=color, width=lw)
        ang = math.radians(300)
        ax, ay = cx + math.cos(ang)*r*0.8, cy + math.sin(ang)*r*0.8
        draw.line([ax, ay, ax - r*0.25, ay - r*0.05], fill=color, width=lw)
        draw.line([ax, ay, ax - r*0.05, ay + r*0.25], fill=color, width=lw)
    elif key == "robot":
        draw.rectangle([cx-r*0.5, cy-r*0.4, cx+r*0.5, cy+r*0.4], outline=color, width=lw)
        draw.ellipse([cx-r*0.2, cy-r*0.25, cx-r*0.05, cy-r*0.1], fill=color)
        draw.ellipse([cx+r*0.05, cy-r*0.25, cx+r*0.2, cy-r*0.1], fill=color)
        draw.line([cx, cy-r*0.4, cx, cy-r*0.65], fill=color, width=lw)
        draw.ellipse([cx-lw, cy-r*0.65-lw, cx+lw, cy-r*0.65+lw], fill=color)
        draw.line([cx-r*0.5, cy+r*0.1, cx-r*0.8, cy+r*0.3], fill=color, width=lw)
        draw.line([cx+r*0.5, cy+r*0.1, cx+r*0.8, cy+r*0.3], fill=color, width=lw)
    elif key == "idea":
        draw.ellipse([cx-r*0.5, cy-r*0.8, cx+r*0.5, cy+r*0.15], outline=color, width=lw)
        draw.line([cx-r*0.2, cy+r*0.15, cx-r*0.2, cy+r*0.4], fill=color, width=lw)
        draw.line([cx+r*0.2, cy+r*0.15, cx+r*0.2, cy+r*0.4], fill=color, width=lw)
        draw.line([cx-r*0.2, cy+r*0.4, cx+r*0.2, cy+r*0.4], fill=color, width=lw)
    elif key == "factory":
        draw.rectangle([cx-r*0.8, cy, cx+r*0.8, cy+r*0.6], outline=color, width=lw)
        draw.line([cx-r*0.8, cy, cx-r*0.8, cy-r*0.4, ], fill=color, width=lw)
        draw.line([cx-r*0.8, cy-r*0.4, cx-r*0.45, cy], fill=color, width=lw)
        draw.line([cx-r*0.1, cy, cx-r*0.1, cy-r*0.55], fill=color, width=lw)
        draw.line([cx-r*0.1, cy-r*0.55, cx+r*0.3, cy], fill=color, width=lw)
        draw.line([cx+r*0.55, cy-r*0.25, cx+r*0.55, cy], fill=color, width=lw)
    else:
        draw.ellipse([cx-r*0.6, cy-r*0.6, cx+r*0.6, cy+r*0.6], outline=color, width=lw)

diagrams._ICON_FN = draw_icon   # 圖示繪製注入，必須在 draw_icon 定義之後
if VIDEO_STYLE == "editorial":
    editorial.theme_diagrams()

def make_title_slide(topic_title, topic_tag, bold_path, reg_path, out_path, asset_key="ev_line", image_path=None,
                     problem=None, conclusion=None, savings=None, source=None):
    if VIDEO_STYLE == "editorial":
        return editorial.title_slide(topic_title, topic_tag, problem, bold_path, reg_path,
                                     DISPLAY_FONT or bold_path, out_path,
                                     conclusion=conclusion, savings=savings, source=source)
    img  = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(img)
    draw_bg_gradient(img)
    draw_hero_photo(img, asset_key, image_path)
    draw = ImageDraw.Draw(img)

    font_eyebrow  = ImageFont.truetype(bold_path, 30)
    font_title    = ImageFont.truetype(DISPLAY_FONT or bold_path, 96)
    font_subtitle = ImageFont.truetype(reg_path,  38)
    font_brand    = ImageFont.truetype(bold_path, 32)
    font_small    = ImageFont.truetype(reg_path,  26)

    # 眉標（系列品牌）
    draw.text((80, 150), f"{SERIES_NAME_ZH} · {SERIES_NAME_EN}", font=font_eyebrow, fill=ACCENT_LT)
    draw_accent_line(draw, 194, 200)

    # 大標題（換行）
    title_y = 250
    title_y = draw_wrapped(draw, topic_title, font_title, 80, title_y, int(W * 0.68), WHITE, 1.15)

    # 標籤 badge
    badge_text = f"  #{topic_tag}  "
    bbox = draw.textbbox((0, 0), badge_text, font=font_subtitle)
    bw = bbox[2] - bbox[0] + 20
    bh = bbox[3] - bbox[1] + 16
    draw.rounded_rectangle([80, title_y + 40, 80 + bw, title_y + 40 + bh], radius=8, fill=ACCENT)
    draw.text((90, title_y + 48), badge_text.strip(), font=font_subtitle, fill=WHITE)

    # 品牌
    draw.text((80, H - 160), "欣晨工業有限公司", font=font_brand, fill=WHITE)
    draw.text((80, H - 115), "Hsin-Chan Industrial Co., Ltd. · Since 1996", font=font_small, fill=GRAY)

    # 雙主持人標示

    img.save(out_path)

def _fit_lines(draw, text, font_path, max_w, max_lines, start, stop):
    """由大到小試字級，回傳能在 max_lines 行內排下的 (字型, 各行)"""
    for size in range(start, stop - 1, -4):
        font = ImageFont.truetype(font_path, size)
        lines = _wrap_cjk(draw, text, font, max_w)
        if len(lines) <= max_lines:
            return font, lines
    font = ImageFont.truetype(font_path, stop)
    return font, _wrap_cjk(draw, text, font, max_w)[:max_lines]


def make_thumbnail(title, bold_path, out_path, image_path=None):
    if VIDEO_STYLE == "editorial":
        return editorial.thumbnail(title, bold_path, DISPLAY_FONT or bold_path, out_path)
    """YouTube 自訂縮圖（1280×720 JPEG）

    YouTube 自動挑的影格常是說明投影片中段，手機上縮成一張郵票大小時
    什麼字都看不清楚。觀眾決定點不點只看縮圖與標題，縮圖要做到：
    一句鉤子、大到手機上也讀得到、高對比。片名以「：」拆成鉤子與解方兩段。
    """
    m = re.match(r"(.+?[：？?])\s*(.+)", title)
    hook, answer = (m.group(1).rstrip("："), m.group(2)) if m else (title, "")

    img = Image.new("RGB", (W, H))
    draw_bg_gradient(img)
    draw_hero_photo(img, "ev_line", image_path)
    # 左側再壓暗一層，任何底圖上大字都讀得到
    shade = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(shade)
    for x in range(W):
        sd.line([(x, 0), (x, H)], fill=int(200 * max(1 - x / (W * 0.75), 0)))
    img.paste(Image.new("RGB", (W, H), BG), (0, 0), shade)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, W, 14], fill=ACCENT)
    d.text((90, 80), "第一性原理拆解智慧製造", font=ImageFont.truetype(bold_path, 52), fill=ACCENT_LT)

    f_hook, hook_lines = _fit_lines(d, hook, DISPLAY_FONT or bold_path, 1250, 3, 170, 100)
    y = 190
    lh = int(f_hook.size * 1.18)
    for line in hook_lines:
        d.text((90, y), line, font=f_hook, fill=WHITE, stroke_width=5, stroke_fill=BG)
        y += lh

    if answer:
        f_ans, ans_lines = _fit_lines(d, answer, bold_path, 1300, 2, 72, 50)
        y += 30
        pad = 22
        alh = int(f_ans.size * 1.3)
        box_w = max(d.textbbox((0, 0), l, font=f_ans)[2] for l in ans_lines) + pad * 2
        d.rounded_rectangle([90, y, 90 + box_w, y + alh * len(ans_lines) + pad * 2 - (alh - f_ans.size)],
                            radius=14, fill=ACCENT)
        for k, line in enumerate(ans_lines):
            d.text((90 + pad, y + pad + k * alh), line, font=f_ans, fill=WHITE)

    d.text((90, H - 110), "欣晨工業 Hsin-Chan Industrial", font=ImageFont.truetype(bold_path, 40), fill=GRAY)
    img.resize((1280, 720), Image.LANCZOS).save(out_path, "JPEG", quality=90)


def set_youtube_thumbnail(video_id, thumb_path, youtube=None):
    """上傳自訂縮圖。頻道沒完成電話驗證時 YouTube 回 403，只警告不中斷"""
    youtube = youtube or _youtube_client()
    if not youtube or not video_id:
        return False
    try:
        youtube.thumbnails().set(videoId=video_id,
                                 media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")
                                 ).execute()
        print(f"✅ 自訂縮圖已設定：{video_id}")
        return True
    except Exception as e:                              # noqa: BLE001
        msg = str(e)
        if "403" in msg or "forbidden" in msg.lower():
            reason = re.search(r"'reason': '([^']+)'", msg)
            print("   ⚠️  無法設定自訂縮圖（" + (reason.group(1) if reason else "403") + "）："
                  "頻道通常需先完成電話驗證（YouTube Studio → 設定 → 頻道 → 功能使用資格）")
            alert("YouTube 拒絕自訂縮圖：頻道需完成電話驗證（YouTube Studio → 設定 → 頻道 → "
                  "功能使用資格 → 中階功能）。驗證後手動執行「補齊舊集數」工作流程，舊集數也會換上縮圖。")
        else:
            print(f"   ⚠️  自訂縮圖上傳失敗：{msg[:200]}")
            alert(f"自訂縮圖上傳失敗：{msg[:200]}")
        return False


def _raw_visual(key, image_path):
    """雜誌白版面用的素材：保留自然色（深色版面才需要壓暗偏藍）"""
    if image_path and Path(image_path).exists():
        return Image.open(image_path).convert("RGB"), "photo"
    meta = ASSETS.get(key) or ASSETS[ASSET_KEYS[0]]
    src = Image.open(PHOTO_DIR / meta["file"]).convert("RGB")
    if meta["kind"] == "cad":
        out = Image.merge("RGBA", (*src.split(), _chroma_key_alpha(src)))
        return out.crop(out.getbbox()), "cad"
    return src, "photo"


def make_chapter_slide(index, total, title, bullets, icon_key, asset_key, bold_path, reg_path, out_path,
                       image_path=None, diagram=None, bullet_icons=None, source=None):
    if VIDEO_STYLE == "editorial":
        visual = _raw_visual(asset_key, image_path)
        args = (index, total, title, bullets, bold_path, reg_path, DISPLAY_FONT or bold_path)
        n = diagrams.element_count(diagram)
        editorial.chapter_slide(*args, out_path, diagram=diagram, visual=visual, bullet_icons=bullet_icons,
                                source=source)
        if n < 2:
            return None
        # 圖解逐步出現：每個元素一個畫面狀態，由 build_segment 依台詞時間切換
        out_path = Path(out_path)
        states = []
        for k in range(1, n + 1):
            sp = out_path.with_name(f"{out_path.stem}_s{k}.png")
            editorial.chapter_slide(*args, sp, diagram=diagram, visual=visual, reveal=k, n_states=n,
                                    bullet_icons=bullet_icons, source=source)
            states.append(sp)
        return {"states": states, "transition": REVEAL_TRANSITION.get(diagram.get("type"), "fade"),
                "labels": [str(l) for l in diagram.get("labels", [])][:n]}
    """每個 beat 一張：左欄圖說文字，右側放圖解或照片

    右側優先畫「圖解」——教學型內容靠結構圖傳達關係，照片只能營造氣氛。
    沒有圖解時才退回照片，讓畫面仍有內容。
    """
    img  = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(img)
    draw_bg_gradient(img)

    # 圖先鋪，文字後畫，確保文字永遠在最上層
    panel_x = int(W * 0.54)
    if not (diagram and diagrams.draw_diagram(img, diagram, panel_x, W, H, bold_path)):
        draw_asset_panel(img, asset_key, panel_x, image_path=image_path)
    draw = ImageDraw.Draw(img)

    font_eyebrow = ImageFont.truetype(bold_path, 28)
    font_title   = ImageFont.truetype(DISPLAY_FONT or bold_path, 66)
    font_bullet  = ImageFont.truetype(reg_path,  38)
    font_small   = ImageFont.truetype(reg_path,  24)
    font_host    = ImageFont.truetype(reg_path,  24)

    draw.text((80, 70), f"{SERIES_NAME_ZH} · {SERIES_NAME_EN}", font=font_small, fill=DARK_GRAY)
    draw.text((80, 110), f"CHAPTER {index:02d} / {total:02d}", font=font_eyebrow, fill=ACCENT_LT)
    draw_accent_line(draw, 155, 160)

    text_w   = panel_x - 110          # 文字欄保留與圖片的間距
    bullet_w = text_w - 40

    # 先量「圖示＋標題＋分隔線＋條列」整塊高度，再置中於可用區間
    ICON_BLOCK = 92
    block_h = ICON_BLOCK
    block_h = draw_wrapped(draw, title, font_title, 80, block_h, text_w, WHITE, 1.2, dry=True) + 90
    for bullet in bullets:
        block_h = draw_wrapped(draw, bullet, font_bullet, 114, block_h, bullet_w, GRAY, 1.45, dry=True) + 26

    band_top, band_bottom = 215, H - 200
    y = max(band_top, band_top + (band_bottom - band_top - block_h) // 2)

    # 小圖示徽章：保留原本的符號語彙，但不再與照片爭版面
    draw_icon(draw, icon_key, 80 + 30, y + 30, 30)
    y += ICON_BLOCK

    y = draw_wrapped(draw, title, font_title, 80, y, text_w, WHITE, 1.2)

    y += 40
    draw.rectangle([80, y, 80 + text_w, y + 2], fill=DARK_GRAY)
    y += 50

    for bullet in bullets:
        draw.ellipse([80, y + 14, 93, y + 27], fill=ACCENT_LT)
        y = draw_wrapped(draw, bullet, font_bullet, 114, y, bullet_w, GRAY, 1.45)
        y += 26

    # 章節進度條：用有功能的元素填滿下方留白，順便把「第幾章 / 共幾章」
    # 從文字變成一眼可見的視覺資訊，觀眾知道自己看到哪裡了。
    bar_y, bar_h = H - 150, 4
    draw.rectangle([80, bar_y, 80 + text_w, bar_y + bar_h], fill=(26, 34, 54))
    done = int(text_w * index / max(total, 1))
    draw.rectangle([80, bar_y, 80 + done, bar_y + bar_h], fill=ACCENT_LT)
    for i in range(1, total):                      # 每章一個刻度
        tick = 80 + int(text_w * i / total)
        draw.rectangle([tick, bar_y - 3, tick + 1, bar_y + bar_h + 3], fill=BG)

    draw_logo_watermark(draw, font_small, right_edge=80 + text_w)
    img.save(out_path)

def make_cta_slide(quote, cta_question, bold_path, reg_path, out_path, sources=None):
    if VIDEO_STYLE == "editorial":
        return editorial.cta_slide(quote, cta_question, bold_path, reg_path, DISPLAY_FONT or bold_path, out_path,
                                   sources=sources)
    img  = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(img)
    draw_bg_gradient(img)

    font_tag   = ImageFont.truetype(reg_path,  24)
    font_cta   = ImageFont.truetype(DISPLAY_FONT or bold_path, 50)
    font_q     = ImageFont.truetype(reg_path,  32)
    font_info  = ImageFont.truetype(reg_path,  34)
    font_sub   = ImageFont.truetype(reg_path,  30)
    font_small = ImageFont.truetype(reg_path,  24)

    draw.text((80, 70), f"{SERIES_NAME_ZH} · {SERIES_NAME_EN}", font=font_tag, fill=DARK_GRAY)
    draw_accent_line(draw, 130, 80)

    text_w     = int(W * 0.70)
    CONTACT_H  = 180

    # 先量「金句＋互動問句＋聯絡資訊」整塊高度，再置中，避免中段出現大片留白
    qh  = draw_wrapped(draw, f"「{quote}」", font_cta, 80, 0, text_w, WHITE, 1.25, dry=True) + 30
    qah = draw_wrapped(draw, cta_question, font_q, 80, qh, text_w, ACCENT_LT, 1.4, dry=True) + 60
    block_h = qah + CONTACT_H

    band_top, band_bottom = 200, H - 220
    y = max(band_top, band_top + (band_bottom - band_top - block_h) // 2)
    quote_top = y

    y = draw_wrapped(draw, f"「{quote}」", font_cta, 80, y, text_w, WHITE, 1.25)
    y += 30
    y = draw_wrapped(draw, cta_question, font_q, 80, y, text_w, ACCENT_LT, 1.4)

    y += 60
    draw.text((80, y),       "網站｜www.hsinchan.com",   font=font_info, fill=ACCENT_LT)
    draw.text((80, y + 60),  "電話｜03-381-4497",        font=font_info, fill=ACCENT_LT)
    draw.text((80, y + 120), "Email｜hc3814497@gmail.com", font=font_sub,  fill=GRAY)

    draw.rectangle([80, H - 180, W - 80, H - 178], fill=DARK_GRAY)
    draw.text((80, H - 160), "欣晨工業有限公司", font=font_sub,   fill=WHITE)
    draw.text((80, H - 115), "台灣桃園 · 1996年創立 · 30年精密製造經驗", font=font_small, fill=GRAY)


    img.save(out_path)

# ── Claude API ───────────────────────────────────────────────────────────────
TOPIC_MODE = os.environ.get("TOPIC_MODE", "trending")   # trending／rotation
# 選題決定這集有沒有人要看（使用者 2026-12-15：「重點是解決的問題是否是大家所需要的」），
# 要判斷需求廣度與代價，用 Opus（約 US$0.35／集）；TOPIC_MODEL=claude-haiku-5-5 可省到約 US$0.05
TOPIC_MODEL = os.environ.get("TOPIC_MODEL", SCRIPT_MODEL)
TOPIC_PRICE = {"in": 0.10, "out": 0.50} if "haiku" in TOPIC_MODEL else {"in": 4.0, "out": 20.0}

# 選題範圍：欣晨是做設備開發的，節目聚焦最具未來性、而且需要大量新設備與新製程的產業。
# 每週在這些主題裡挑最熱門的新聞，近四集用過的主題先避開。前九項由使用者指定（2026-12-15）。
FUTURE_THEMES = [
    "人形機器人", "無人機", "資料中心", "半導體製程", "電動車", "自動化生產設備", "五軸加工機",
    "3D 列印（積層製造）", "小型模組化核反應爐（SMR）", "先進封裝（CoWoS、面板級封裝、玻璃基板）",
    "矽光子與共同封裝光學（CPO）", "液冷散熱與熱管理", "碳化矽與氮化鎵功率半導體", "固態電池與電池製造",
    "氫能與燃料電池", "儲能系統", "低軌衛星與太空製造", "AMR 與智慧倉儲", "手術與醫療機器人",
    "AI 視覺檢測",
]
# 每集＝一個未來產業 × 一個智慧製造元素：談這個產業要量產時，這個元素解決哪一個決策的資訊落差
SMART_MFG_ELEMENTS = [
    "感測與線上量測", "工業物聯網與 OPC UA", "邊緣運算", "數位孿生", "AI 視覺檢測", "預知保養",
    "MES 與生產排程", "閉環製程控制", "製程參數最佳化", "品質追溯與數據", "能源管理",
    "協作機器人", "AMR 與廠內物流", "柔性產線與快速換線", "AI 生產規劃",
]


def twd(n):
    """新台幣金額寫成「1.8 億」「350 萬」"""
    n = float(n or 0)
    if n >= 1e8:
        return f"NT${n / 1e8:.1f} 億"
    if n >= 1e4:
        return f"NT${n / 1e4:,.0f} 萬"
    return f"NT${n:,.0f}"


TOPIC_SOURCES = []   # 選題時搜尋到的參考報導（已編號），腳本與畫面引用 [n]


def pick_trending_topic(date_str):
    """先找大家真的需要解決的問題，再決定題目

    觀眾會點進來、會看完，只因為這集解決了他正在痛的問題；熱門新聞只是「為什麼是現在」
    的佐證。這一步列出 5 個候選問題，依需求廣度、代價、迫切性、可解性、設備開發視角評分，
    選最高分的一個，並附需求證據。任何失敗都回傳 None，改用知識圖譜輪播。
    """
    try:
        past = json.loads((Path(__file__).resolve().parent.parent / "videos.json")
                          .read_text(encoding="utf-8"))["episodes"]
        past_titles = "\n".join(f"- {e['title']}" for e in past) or "（尚無）"
    except Exception:                                   # noqa: BLE001
        past_titles = "（讀取失敗）"
    prompt = f"""你是 YouTube 節目《{SERIES_NAME_ZH}》的選題編輯。今天是 {date_str}（台灣時間）。
節目觀眾是台灣製造業的老闆、廠長與工程師；每集用第一性原理與馬斯克五步（質疑、刪除、簡化、加速、自動化）
拆解一個智慧製造題目，並由「點（單機）→ 線（產線）→ 面（全廠與供應鏈）」展開。

製作節目的欣晨工業是**設備開發商**，所以題目只從下列 20 個最具未來性的產業主題中挑選：
{chr(10).join(f"  - {t}" for t in FUTURE_THEMES)}

每一集還要搭配**一個智慧製造元素**，題目＝「未來產業 × 智慧製造元素」，從下列挑最貼切的一個：
{"、".join(SMART_MFG_ELEMENTS)}
這個元素要回答：該產業要量產時，它讓哪一個決策所需的資訊及時就位（例：「人形機器人 × 數位孿生產線」、
「SMR × 預知保養」、「先進封裝 × AI 視覺檢測」）。

── 選題的核心：先找「大家真的需要解決的問題」，再談題目 ──
觀眾會點進來、會看完，只因為這集解決了他正在痛的問題。熱門新聞只是「為什麼是現在」的佐證，
不是選題的起點。好題目的問題要同時具備：
  - 很多人有：不是單一廠的特例，而是一整類工廠、工程師或設備買家都會遇到
  - 代價很具體：每天、每批、每台在損失時間、良率、能源、人力或訂單，說得出量級
  - 他們正在找答案：論壇提問、技術社群討論、產業報導的瓶頸、徵才需求、客戶詢問都在出現
  - 這一集能給出可以照做的答案：判斷方法、計算式、門檻數字、檢核清單，而不是「趨勢很重要」

請用網路搜尋（產業新聞、技術論壇與社群的提問、產業協會與研究機構的調查、大廠的量產瓶頸報導），
在上列 20 個主題內找出**最近 14 天**正在發生、而且**損失金額最高**的具體問題：
1. 先列出 5 個候選問題，每個都要寫清楚「誰、在哪個現場、損失什麼」，並附需求證據
2. 每個候選估算新台幣金額（這是選題的主要依據）：
   - loss_per_plant：一家典型受影響工廠「每年」損失多少（報廢、停線、重工、賠償、能源、人力、丟單）
   - plants：台灣大約有多少家工廠有這個問題
   - loss_total：loss_per_plant × plants
   - basis：估算式與依據（例：「每週 3 次漏液退貨 × 每次賠一櫃 120 萬 × 50 週 ≈ 1.8 億／年」）。
     數字要來自搜尋到的資料或可推導的物理與成本關係；不確定就用保守的量級，絕對不要編造精確值
3. 另依下列四項各給 1-5 分：需求廣度、迫切性（近兩週的事件）、
   可解性（這一集能不能給出照做就有效的答案）、設備開發視角（欣晨這種設備開發商最有資格回答）
4. **在可解性 ≥ 3 的候選中，選 loss_total 最高的一個**；金額相近（差距 20% 內）時選可解性高的
5. 不要與下列已播出的集數重複；最近四集已用過的產業主題先避開
{past_titles}

只輸出一個 JSON 物件，不要其他文字：
{{"candidates": [{{"problem": "候選問題（誰、哪裡、損失什麼）",
                  "loss_per_plant": 0, "plants": 0, "loss_total": 0, "basis": "估算式與依據",
                  "scores": {{"需求廣度": 1, "迫切性": 1, "可解性": 1, "設備開發視角": 1}}}}],
  "chosen_index": 0,
  "loss_per_plant": 0, "plants": 0, "loss_total": 0, "basis": "選定問題的估算式與依據",
  "theme": "所屬主題（上列 20 個之一，原文照抄）",
  "element": "智慧製造元素（上列之一，原文照抄）",
  "problem": "選定的問題（20-40字，具體到誰、哪裡、損失多少錢，例：『液冷冷板廠測漏站漏判，一次退貨賠整櫃伺服器上百萬』）",
  "who": "最需要這集的觀眾是誰（例：月產千件以下的精密加工廠廠長）",
  "takeaway": "看完能帶走的具體東西：一個判斷方法或計算式＋門檻數字＋檢核清單（40-80字）",
  "title": "題目（12-24字，含產業與智慧製造元素）",
  "tag": "短標籤（8字內）",
  "angle": "拆解方向：從哪個關鍵設備或零組件切入，點→線→面怎麼展開（60-120字）",
  "why_hot": "為什麼是現在：引用具體事件與日期（80字內）",
  "sources": [{{"title": "報導或討論的標題", "url": "https://...", "date": "YYYY-MM-DD", "kind": "需求證據 或 新聞"}}]}}
sources 至少 2 則、必須是搜尋到的真實內容，其中至少一則是「需求證據」（有人正在問、正在痛、或調查顯示普遍存在）。"""
    try:
        ac = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        haiku = "haiku" in TOPIC_MODEL
        extra = {} if haiku else {"output_config": {"effort": "medium"}}
        # 新版 web_search（動態篩選）只支援 Opus／Sonnet；Haiku 用基本版
        tool = "web_search_20250305" if haiku else "web_search_20260209"
        with ac.messages.stream(
            model=TOPIC_MODEL, max_tokens=10000, **extra,
            tools=[{"type": tool, "name": "web_search", "max_uses": 7}],
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
        u = msg.usage
        cost = (u.input_tokens * TOPIC_PRICE["in"] + u.output_tokens * TOPIC_PRICE["out"]) / 1e6 \
            + (getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0) * SEARCH_EACH
        SCRIPT_COST_USD.append(cost)
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        data = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        srcs = [x for x in data.get("sources", []) if str(x.get("url", "")).startswith("http")]
        if not data.get("title") or not data.get("angle") or len(srcs) < 2:
            raise ValueError("缺少題目、角度或至少兩則來源")
        if not data.get("problem") or not data.get("takeaway"):
            raise ValueError("缺少選定的問題或觀眾能帶走的東西")
        theme = next((t for t in FUTURE_THEMES if t.split("（")[0] in str(data.get("theme", ""))), None)
        if not theme:
            raise ValueError(f"主題不在 20 個未來產業之內：{data.get('theme')}")
        element = next((x for x in SMART_MFG_ELEMENTS if x in str(data.get("element", ""))), None)
        if not element:
            raise ValueError(f"缺少智慧製造元素或不在清單內：{data.get('element')}")
        print(f"🔥 熱門選題：［{theme} × {element}］{data['title']}（≈ US${cost:.2f}）")
        def _num(v):
            try:
                return float(str(v).replace(",", ""))
            except ValueError:
                return 0.0

        cands = data.get("candidates", [])[:5]
        for c in sorted(cands, key=lambda c: -_num(c.get("loss_total"))):
            solv = (c.get("scores") or {}).get("可解性", "?")
            print(f"   候選 {twd(_num(c.get('loss_total'))):>10}／年（可解性 {solv}）：{str(c.get('problem', ''))[:56]}")
        # 規則是「可解性 ≥ 3 的候選中選金額最高」；模型沒照做就留下紀錄
        ok = [c for c in cands if _num((c.get("scores") or {}).get("可解性", 0)) >= 3]
        if ok and _num(data.get("loss_total")) < 0.8 * max(_num(c.get("loss_total")) for c in ok):
            alert(f"選題沒有選到金額最高的問題（選定 {twd(_num(data.get('loss_total')))}，"
                  f"最高 {twd(max(_num(c.get('loss_total')) for c in ok))}）")
        print(f"   ✅ 選定問題：{data['problem']}")
        print(f"   💰 損失金額：每家每年約 {twd(_num(data.get('loss_per_plant')))} × 約 {int(_num(data.get('plants')))} 家"
              f" ≈ {twd(_num(data.get('loss_total')))}／年（{str(data.get('basis', ''))[:80]}）")
        print(f"   觀眾：{data.get('who', '')}")
        print(f"   帶走：{data['takeaway']}")
        print(f"   為什麼是現在：{data.get('why_hot', '')}")
        for x in srcs[:4]:
            print(f"   來源：{x.get('date', '')} {x.get('title', '')[:40]} {x['url'][:90]}")
        angle = (f"本集要解決的問題（已依損失金額選定，problem_statement 與開場必須以它為準）：{data['problem']}\n"
                 f"損失金額：每家每年約 {twd(_num(data.get('loss_per_plant')))}，台灣約 {int(_num(data.get('plants')))} 家，"
                 f"合計約 {twd(_num(data.get('loss_total')))}／年（估算依據：{data.get('basis', '')}）。"
                 f"開場第一句就要講出這個金額量級，讓觀眾知道這個問題值多少錢；金額是估算，台詞要說「大約」「量級」\n"
                 f"最需要這集的觀眾：{data.get('who', '')}\n"
                 f"觀眾看完必須能帶走：{data['takeaway']}\n"
                 f"所屬產業：{theme}\n智慧製造元素：{element}（本集要說清楚它在這個產業縮短了哪一個決策的資訊距離）\n"
                 f"拆解方向：{data['angle']}")
        global TOPIC_SOURCES
        TOPIC_SOURCES = [{"id": i, "title": str(x.get("title", "")).strip(), "publisher": "",
                          "date": str(x.get("date", "")).strip(), "url": str(x["url"]).strip()}
                         for i, x in enumerate(srcs[:4], 1)]
        angle += f"\n為什麼是現在：{data.get('why_hot', '')}\n" + \
                "\n".join(f"參考報導 [{x['id']}]：{x['date']} {x['title']} {x['url']}" for x in TOPIC_SOURCES)
        return data["title"].strip(), (data.get("tag") or data["title"])[:8].strip(), angle
    except Exception as e:                              # noqa: BLE001
        print(f"   ⚠️  熱門選題失敗，改用知識圖譜輪播：{str(e)[:150]}")
        alert(f"熱門選題失敗，本週改用固定輪播題目：{str(e)[:150]}")
        return None


def get_today_topic():
    """選出本集題目：優先用近兩週最熱門的題目，失敗時退回知識圖譜輪播

    知識圖譜的說明：

    每集是「主概念 × 相關概念 × 切入視角」的交會點，而不是單講一個名詞，
    所以有限的概念能持續展開成新內容（實測 10 年內 289 集不重複）。
    """
    tw_now   = datetime.now(timezone(timedelta(hours=8)))
    date_str = tw_now.strftime("%Y-%m-%d")

    # 用現成腳本測試時不必選題（也不花 Anthropic 額度）
    if TOPIC_MODE == "trending" and not os.environ.get("FIXTURE_SCRIPT"):
        print(f"📅 日期：{date_str}")
        picked = pick_trending_topic(date_str)
        if picked:
            title, tag, angle = picked
            print(f"📌 本集題目：{title}")
            return title, tag, angle, date_str

    primary, partner, lens = topics.pick_episode(tw_now.date())
    title, tag, angle = topics.describe(primary, partner, lens)

    print(f"📅 日期：{date_str}（第 {topics.week_index(tw_now.date())} 週）")
    print(f"📌 本集題目：{title}")
    print(f"   維度：{topics.DIMENSIONS[primary['dim']]} × {topics.DIMENSIONS[partner['dim']]}")
    print(f"   切入視角：{lens[0]}")
    return title, tag, angle, date_str

ICON_ENUM_HINT = "gear / sensor / chip / heat / data / network / check / warning / cycle / robot / idea / factory"
PHOTO_ENUM_HINT = " / ".join(f"{k}（{v['desc']}）" for k, v in ASSETS.items())
DIAGRAM_HINT = "\n".join(f"  * {k}：{v}" for k, v in diagrams.DIAGRAM_TYPES.items())

def _norm_url(u):
    u = str(u).strip().rstrip("/").replace("http://", "https://", 1)
    m = re.match(r"(https://)(?:www\.)?([^/]+)(.*)", u)
    return (m.group(1) + m.group(2).lower() + m.group(3)) if m else u


def _search_urls(msg):
    """這次回應裡搜尋結果出現過的所有網址"""
    urls = set()
    for b in getattr(msg, "content", None) or []:
        if getattr(b, "type", "") != "web_search_tool_result":
            continue
        content = getattr(b, "content", None)
        for r in content if isinstance(content, list) else []:
            u = getattr(r, "url", None) or (r.get("url") if isinstance(r, dict) else None)
            if u:
                urls.add(_norm_url(u))
    return urls


def iter_beats(script):
    yield from script.get("concept_beats", [])
    for dim in script.get("dimensions", []):
        yield from dim.get("beats", [])
    yield from script.get("reflection_beats", [])


def filter_sources(script, msg=None):
    """只留下真的搜尋到的來源：網址必須出現在選題的參考報導或這次的搜尋結果裡

    畫面上標的出處是觀眾判斷可不可信的依據，模型自己組出來的網址一則都不能上片。
    """
    allowed = {_norm_url(x["url"]) for x in TOPIC_SOURCES}
    if msg is not None:
        allowed |= _search_urls(msg)
    kept, dropped, seen = [], [], set()
    for x in script.get("sources") or []:
        if not isinstance(x, dict):
            continue
        try:
            i = int(x.get("id"))
        except (TypeError, ValueError):
            continue
        url = str(x.get("url", "")).strip()
        if i in seen or not url.startswith("http") or _norm_url(url) not in allowed:
            dropped.append(url or str(x.get("title", "")))
            continue
        seen.add(i)
        kept.append({"id": i, "title": str(x.get("title", "")).strip()[:120],
                     "publisher": str(x.get("publisher", "")).strip()[:20],
                     "date": str(x.get("date", "")).strip()[:10], "url": url})
    # 段落引用了參考報導 [n] 卻沒列進清單：用選題時的資料補上
    cited = " ".join([str(script.get("hook_source", ""))] + [str(b.get("source", "")) for b in iter_beats(script)])
    for t in TOPIC_SOURCES:
        if t["id"] not in seen and f"[{t['id']}]" in cited:
            kept.append(dict(t))
            seen.add(t["id"])
    script["sources"] = sorted(kept, key=lambda x: x["id"])
    for u in dropped:
        print(f"   🗑️  刪除查無搜尋紀錄的來源：{u[:90]}")
    beats = list(iter_beats(script))
    kinds = [source_label(b.get("source"), script["sources"]) for b in beats]
    n_ref = sum(k.startswith("資料來源") for k in kinds)
    n_est = sum(k.startswith("欣晨估算") for k in kinds)
    print(f"   📚 資料來源 {len(script['sources'])} 則；{len(beats)} 段中 {n_ref} 段引用來源、{n_est} 段標示估算")
    if TOPIC_SOURCES and not script["sources"]:
        alert("本集腳本沒有任何可查證的資料來源（全部被刪除或沒有列出），畫面只會標示估算")
    return script


def _src_name(x):
    """畫面上的來源名稱：媒體名（模型填的，較好認），沒有就用網域；後面接年月"""
    name = x.get("publisher") or ""
    if not (1 <= len(name) <= 14):
        m = re.match(r"https?://(?:www\.)?([^/]+)", x.get("url", ""))
        name = m.group(1) if m else ""
    date = x.get("date", "")[:7]
    return f"{name} {date}".strip()


def source_label(src, sources):
    """把腳本的 source 欄位轉成頁尾文字；無法對應的引用不顯示（寧缺勿錯）"""
    s = str(src or "").strip()
    if not s:
        return ""
    if s.startswith(("估算", "推算")):
        body = re.split(r"[：:]", s, 1)[1].strip() if re.search(r"[：:]", s) else ""
        return f"欣晨估算：{body}" if body else "欣晨估算"
    by_id = {x["id"]: x for x in sources or []}
    refs = [by_id[int(n)] for n in dict.fromkeys(re.findall(r"\[(\d+)\]", s)) if int(n) in by_id]
    if refs:
        return "資料來源 " + "・".join(f"[{x['id']}] {_src_name(x)}" for x in refs[:3])
    return ""


def extract_script_json(msg):
    """從回應中取出腳本 JSON

    回應裡不只有答案：思考開啟時 content[0] 可能是 thinking block，
    開放網頁搜尋後還會夾雜搜尋結果區塊與模型的說明文字。
    直接把所有 text 串起來會讓 JSON 解析失敗，所以逐層退讓：
    整段能解析就用整段，否則取最外層的大括號區間。
    """
    raw = "".join(
        b.text for b in msg.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ).strip()

    if raw.startswith("```"):
        parts = raw.split("```")
        if len(parts) > 1:
            raw = parts[1]
            if raw.startswith("json"):
                raw = raw[4:]
    raw = raw.strip()

    try:
        json.loads(raw)
        return raw
    except json.JSONDecodeError:
        pass

    # 退而求其次：取第一個 { 到最後一個 } 之間，剝掉前後的說明文字
    start, end = raw.find("{"), raw.rfind("}")
    return raw[start:end + 1] if start != -1 and end > start else raw


# Claude Opus 5.5 單價（美元／百萬 token）與網頁搜尋單次費用。
# 只用來在日誌裡估算每次花費，實際帳單以 Anthropic Console 為準。
OPUS_IN_PER_M, OPUS_OUT_PER_M, SEARCH_EACH = 4.0, 20.0, 0.01
OPUS_CACHE_WRITE_PER_M, OPUS_CACHE_READ_PER_M = 5.0, 0.20   # 寫入 1.25 倍、讀取約 1/20
SCRIPT_COST_USD = []   # 每次呼叫的估算花費，含被驗證擋下而重試的


REVIEW_ENABLED = os.environ.get("REVIEW_ENABLED", "true").lower() == "true"


def review_script(script, topic_title, topic_angle):
    """總編輯審稿：照世界一流的標準逐項檢查並直接改寫，改不好就保留原稿

    使用者 2026-12-15：「節目是具世界第一的水準」。第一版腳本只保證「合格」，
    這一步讓另一個角色（不是寫稿的人）用評分表挑毛病再改，比第一稿高一個層次。
    改寫後重新驗證；任何一項不過就用原稿，審稿不會讓這一集失敗。約 US$0.8。
    """
    spent = sum(SCRIPT_COST_USD)
    if spent + 1.0 > RUN_BUDGET_USD:
        print(f"   （已花 US${spent:.2f}，再審稿會超過上限，略過總編輯審稿）")
        return script
    print("🧐 總編輯審稿中...")
    prompt = f"""你是世界頂尖的商業紀錄片總編輯（標準：NHK、BBC、Bloomberg 的產業紀錄片），
審的是《{SERIES_NAME_ZH}》本集腳本。觀眾是台灣製造業的老闆、廠長、工程師，他們點進來是為了解決一個每年讓他們損失大錢的問題。

本集題目：{topic_title}
選題與金額依據：
{topic_angle}

請依下列評分表逐項挑毛病，然後**直接改寫**腳本，讓每一項都達到世界一流：
1. 結論先說：開場前 15 秒內是否講出「誰、損失多少錢、一句話解法、預估可省多少」？不夠快、不夠具體就重寫開場
2. 金額可信：每一個金額都有估算式與假設、偏保守、前後一致（problem_statement、savings_estimate、第四幕必須對得上）
3. 第一性原理深度：是否真的拆到物理或成本的根本限制，而不是換句話說的業界常識；「質疑」要點名是誰訂的要求、「刪除」要說刪什麼
4. 點→線→面：是否同一個案例一路往外擴；每個維度開頭是否交代從上一個尺度延伸
5. 欣晨解法可信：只能用原稿已提到、且屬於欣晨實際提供的產品與服務；說清楚做什麼、為什麼是五步的這一步；
   刪掉任何誇大、保證、或像是捏造的客戶與成效
6. 數字誠實：查不到依據的精確數字改成量級或推導式；不可新增原稿沒有依據的數字
7. 一般人聽得懂：術語第一次出現就用白話解釋；圖解 labels 用白話、順序與台詞講到它的順序一致
8. 節奏與對話：刪掉贅字、重複與空話；每一段都要有新資訊；主持人 B 要像真人一樣追問、質疑，A 再回答
9. 含金量：觀眾看完能帶走算式（實際算一次）、門檻數字、依五步排序的檢核清單、一個常見錯誤與代價

硬性限制（違反就不能用）：
- 輸出**完整 JSON**，結構、欄位、各陣列的段數與原稿完全相同（concept_beats 2、dimensions 3×3、reflection_beats 2）
- 每段台詞總字數維持在原稿的 ±10% 內，整支不可變長
- dimensions 的 name 仍依序以「點：」「線：」「面：」開頭；第二幕不提欣晨；第三幕 beat C 仍是欣晨解法
- sop_steps 仍依質疑→刪除→簡化→加速→自動化排序
- 欄位長度：problem_statement 14-28 字、conclusion 20-36 字、savings_estimate 30 字以內、
  system_impact 30-50 字、video_title 18-28 字（這幾個欄位會上片頭畫面，太長放不下）
- sources 與 hook_source、每段的 source 原樣保留，不可新增或捏造來源；改寫後某段數字沒有出處了，就把 source 改成「估算：…」
- 另加一個頂層欄位 "review_notes"：3-6 條你改了什麼、為什麼（給製作團隊看，不會出現在影片裡）
- 只輸出 JSON，不要其他文字

原稿：
{json.dumps(script, ensure_ascii=False)}"""
    try:
        ac = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        with ac.messages.stream(
            model=SCRIPT_MODEL, max_tokens=32000, output_config={"effort": "medium"},
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
        _log_script_cost(msg, "審稿")
        if msg.stop_reason == "max_tokens":
            raise ValueError("審稿輸出被截斷")
        revised = json.loads(extract_script_json(msg))
        notes = revised.pop("review_notes", [])
        revised["sources"] = script.get("sources", [])   # 來源清單已比對過搜尋紀錄，審稿不得更動
        # 片頭短欄位逐欄把關：審稿改得太長或漏掉，就沿用原稿那一欄，不必整份放棄
        for key, lo, hi in (("problem_statement", 8, 40), ("conclusion", 8, 48),
                            ("savings_estimate", 8, 40), ("system_impact", 8, 70), ("video_title", 10, 36)):
            v = str(revised.get(key, "")).strip()
            if not (lo <= len(v) <= hi) and script.get(key):
                print(f"   ↩️  審稿的 {key} 長度 {len(v)} 不合格，沿用原稿")
                revised[key] = script[key]
        validate_script(revised)
        for n in (notes if isinstance(notes, list) else [notes])[:6]:
            print(f"   ✏️  {str(n)[:120]}")
        print("   ✅ 採用審稿後的版本")
        return revised
    except Exception as e:                              # noqa: BLE001
        print(f"   ⚠️  審稿版本未採用，保留原稿：{str(e)[:160]}")
        return script


def _log_script_cost(msg, attempt):
    """印出這次腳本生成的實際用量與估算花費

    思考 token 計入 output_tokens。重試的每一次都是完整費用，
    所以逐次記錄，收工時加總，才看得出驗證失敗的真實代價。
    """
    u = msg.usage
    searches = getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
    c_write = getattr(u, "cache_creation_input_tokens", 0) or 0
    c_read = getattr(u, "cache_read_input_tokens", 0) or 0
    cost = (u.input_tokens * OPUS_IN_PER_M + u.output_tokens * OPUS_OUT_PER_M
            + c_write * OPUS_CACHE_WRITE_PER_M + c_read * OPUS_CACHE_READ_PER_M) / 1e6 \
        + searches * SEARCH_EACH
    SCRIPT_COST_USD.append(cost)
    label = f"第 {attempt} 次腳本" if isinstance(attempt, int) else attempt
    print(f"   💲 {label}：輸入 {u.input_tokens:,}（快取寫入 {c_write:,}／讀取 {c_read:,}）"
          f"　輸出 {u.output_tokens:,} tokens　搜尋 {searches} 次　≈ US${cost:.3f}")


def generate_video_script(topic_title, topic_angle):
    print(f"🤖 呼叫 {SCRIPT_MODEL} 生成約 12 分鐘長片腳本...")
    ac = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    prompt = f"""你是《{SERIES_NAME_ZH}》（{SERIES_NAME_EN}）節目的編劇，這是一個雙主持人對談節目：
主持人 A 是男性，理性冷靜，擅長拆解數據與物理/成本根本原理；
主持人 B 是女性，擅長追問、幫觀眾把疑惑問出來，並把原理連結到實際應用場景。
兩人要像真人來回討論，B 可以質疑、驚訝、追問，A 再進一步解釋——不是兩人各自唸稿。

目標受眾：製造業從業者、工程師、科技創業者，以及對特斯拉/馬斯克式創新邏輯有興趣的知識型觀眾。
風格：快節奏、語氣像在拆解一個被大家誤解的行業迷思。

── 節目的核心論點（整個系列共用的脊椎，每一集都要服膺它）──
這個節目存在的理由，是用第一性原理**重新定義智慧製造**，而不是介紹一堆技術名詞。

業界現行的定義是一份採購清單，而且是典型的類比推理：
  「裝感測器 ＋ 全廠聯網 ＋ 加上 AI ＝ 工業 4.0 ＝ 智慧製造」
它回答的是「要買什麼」，不是「為什麼」。所以工廠花了大錢，卻說不出到底變聰明在哪裡。

本節目主張的定義，是從製造的物理與經濟本質推導出來的：
  製造的本質，是把物質重新排列成更高價值的形態。
  而所有的浪費，最終都來自同一件事——**決策發生的當下，資訊不足或來得太晚**。
  因此：

    ★ 智慧製造 ＝ 讓決策所需的資訊，在決策發生的地點與時刻就位。★

  它跟「買了多少設備」無關，跟「資訊與決策之間的距離」有關。

這個定義會推導出一切，每一集都要用它當試金石：
  - 感測器的價值，只在於它產出「與某個決策相關」的資訊；量了沒人用的數據是零
  - 網路與邊緣運算的價值，只在於把資訊在「還來得及反應」的時間內送到
  - AI 的價值，只在於把資料變成決策；做不出決策的模型只是昂貴的報表
  - 沒有人會依據它採取行動的儀表板，價值為零——無論它多好看
  - 自動化若沒縮短這個距離，只是把原本愚蠢的動作做得更快

所以每一集在談它的主題時，都要回答同一個問題：
**這項技術，究竟縮短了「哪一個決策」與「哪一份資訊」之間的距離？**
如果答不出來，就要誠實指出它在多數工廠其實是浪費——這種誠實正是本節目的價值所在。

── 改善的執行順序：馬斯克五步演算法（與核心論點互補）──
核心論點回答「智慧製造是什麼」，這套演算法回答「該用什麼順序做」。
五個步驟**有嚴格先後，不可跳過、不可調換**：

  1. 質疑要求 —— 每一條規格都要問「這是誰訂的、為什麼」。
     要求必須掛上一個「人名」，不能是「部門的要求」或「業界慣例」。
     出自聰明人的要求最危險，因為沒有人敢質疑。
  2. 刪除 —— 能刪的零件、製程、工序、報表，一律先刪掉。
     檢驗刪得夠不夠的標準：如果後來沒有被迫加回大約 10%，就是刪得不夠。
  3. 簡化／優化 —— **只有做完前兩步才能做這一步**。
     聰明工程師最常犯的錯，就是去優化一個根本不該存在的東西。
  4. 加快速度 —— 縮短週期時間。但在前三步之前加速，只是更快地做錯事。
  5. 自動化 —— **放在最後**。

本節目對這套演算法的核心主張：
  ★ 台灣製造業最普遍的浪費，就是直接從第 5 步開始——
    把不該存在的流程自動化、為不該存在的零件買機械手臂。★
  馬斯克自己在 Model 3 產線上就犯過這個錯：過度自動化導致產能地獄，
  後來他公開承認「人類被低估了」。連他都會在第 5 步跌倒，這正是最好的警示。

這套演算法要實際用在以下地方，不要只是提一次名詞：
  - 第三幕每個維度的 beat B（第一性原理拆解），要明確對應到第 1、2 步
  - 第三幕每個維度的 beat C（智慧製造應用），要說清楚是在第 3、4、5 步的哪一步
  - 第四幕（盲點警示）要檢驗：這個主題有沒有跳步的風險？
  - **sop_steps 必須依照這五步的順序排列**，先質疑與刪除，最後才談自動化

── 這支影片同時要達成兩個目標，缺一不可 ──
【教育目標】觀眾看完要帶走一個「可以自己拿去用」的思考工具，而不只是聽了一集有趣的故事。
  具體要求：每個維度的「第一性原理拆解」beat，都要示範一個**可以套用到任何產業的提問句**
  （例如：「這個成本裡，有多少是物理必然，有多少只是歷史習慣？」）。
  觀眾應該能在自己的工作現場複述這個問題。寧可把一個觀念講透，也不要蜻蜓點水講五個。

【行銷目標】這支影片就是**欣晨工業的智慧製造解決方案**（使用者 2026-12-15 指定）。看完後觀眾要認定：
  「這個每年讓我損失上千萬的問題，欣晨知道為什麼會發生、知道怎麼解、而且有設備與服務能做到。」
  - 第二幕（為什麼會發生）是純粹的第一性原理拆解，**不提欣晨**——原理站得住，解法才可信
  - 第三幕每個尺度的 beat C 就是「欣晨的解法」：說明欣晨會用哪一項**實際提供的**產品或服務、
    在這個尺度做什麼、為什麼這樣做符合五步的順序。產品與服務只能從下列清單挑，不可另創：
    產品：工業加熱器（最高 1200°C）、熱電偶（K/J/T/E/R/S/B）、一體式料管、碳化矽保護管、耐火材料、
          高濃度奈米氣泡流體模組
    服務：數位雙生自動化設計規劃、機械手臂應用整合、單機自動化設計製造、視覺檢測 AOI、夾治具設計製造、
          設備智能化（PLC／HMI／IoT 改造、遠端監控、預知保養）、高濃度奈米氣泡流體產業應用
    導入方式：現場評估（工程師到廠確認條件）→ 小範圍驗證 → 擴大導入
  - **絕對不可捏造**欣晨的客戶名稱、案例、成效數字或認證；金額與效益是「依本集估算式的預估」，
    台詞要講清楚是預估，並說明依據
  - 語氣是工程師講解決方案，不是業務推銷：不用「最好」「第一」「保證」這類字眼

欣晨工業是台灣桃園1996年創立的精密自動化設備製造商，以豐田生產方式（TPS）為核心哲學，
30 年精密製造經驗，工程師 1-2 個工作日內回覆詢問。

今日主題：{topic_title}
角度提示：{topic_angle}

── 設備開發者的視角（本節目與一般科技頻道最大的不同）──
製作本節目的欣晨工業是設備開發商。觀眾來這裡，不是聽產業新聞摘要，而是想知道：
**這個產業要從實驗室走到量產，需要什麼設備、什麼製程、什麼關鍵零組件，瓶頸卡在哪裡，為什麼。**
所以每一集都要落到具體的設備與製程：哪一道工序、哪一台機器、哪一個參數（溫度、精度、節拍、良率、能耗）
決定了量產的成敗。點→線→面的「點」通常就是那台關鍵設備或那個關鍵零組件。

── 含金量：觀眾點進來是為了解決問題，看完必須真的帶走答案 ──
角度提示裡已經選定「本集要解決的問題」「最需要的觀眾」與「必須帶走的東西」——整集都要服務這三件事。
每一集至少要交付以下四樣，缺一就不合格：
  1. 一個判斷方法或計算式，並用本集案例的數字**實際算一次**給觀眾看
     （例：不良品數 ≈ 產速 × 回饋延遲；一分鐘 6 模、抽檢間隔 2 小時 → 最壞累積 720 模）
  2. 具體的門檻或量級：什麼條件下值得做、什麼條件下不該做（例：月產低於多少、節拍慢於多少秒就先別自動化）
  3. 依五步排序、明天就能照做的檢核清單（就是 sop_steps）
  4. 一個常見錯誤，以及它實際的代價（多少錢、多少時間、多少良率）
不要談趨勢、不要喊口號、不要介紹名詞定義；每一段都要回答「所以我該怎麼做、怎麼判斷」。
寫完自我檢查：如果刪掉某一段，目標觀眾不會少學到任何東西，就把那段改成有用的內容。
video_title 要讓目標觀眾一眼認出「這就是我的問題」，並看得到解法或結果。

── 寫作方法：第一性原理（Elon Musk 式 First Principles Reasoning）──
不要用「業界都這麼說」「大家習慣這樣做」之類的類比式推論（reasoning by analogy）堆砌內容。
可以引用特斯拉 Giga Factory、一體化壓鑄（Giga Press）等公開案例作為示範性佐證；但如果今日主題離汽車製造較遠，
就改用更貼切、可驗證的業界標竿案例，不要每集都硬套特斯拉——落地的主角終究要回到今日主題與欣晨工業的技術領域。

── 全片架構（總長約 11-13 分鐘，五幕，缺一不可）──
第一幕 結論先說（約 60-70 秒）：觀眾前一分鐘就要拿到全部結論，後面才是證明與做法。依序講：
  1. 問題與金額：誰、在哪個現場、每年大約損失多少錢（problem_statement）
  2. 結論：一句話講解法（conclusion，例：「先把測漏站從壓降法改成依漏率選方法，再談自動化」）
  3. 預估能省多少：每家每年大約省多少錢、多久回本（savings_estimate）
  4. 對系統的影響：解決這個關鍵問題，會連帶改變哪些環節（一句話）
  然後告訴觀眾：接下來用第一性原理與五步，從點、線、面三個尺度說明怎麼做到。
  片頭畫面會顯示 problem_statement、conclusion 與 savings_estimate。
第二幕 為什麼會發生（約 2 分鐘，2 個 beats，不提欣晨）：
  beat 1：業界怎麼看這個問題、是哪一種類比推理讓它一直存在（「大家都這樣測」「規格就是這樣訂的」）；
  beat 2：第一性原理拆到底——物理與成本上真正的限制是什麼、損失的錢從哪裡來。
第三幕 解決方案：點 → 線 → 面（約 7 分鐘，3 個維度 x 各 3 個 beats＝9 個 beats）：
  三個維度是同一個問題由小到大的三個尺度，**必須接續同一個具體案例往外擴**，不是三個不相干的話題：
    維度一「點：關鍵設備、零組件或工站」——從一台設備、一個關鍵零組件或一個工站切入，要有具體的設備、數字與現場畫面
      （例：一台 300 噸射出機的料管溫度、一個熱電偶的反應時間、一次換模的分鐘數）；
    維度二「線：整條產線」——上一個「點」的結論放到整條產線上會發生什麼：前後站的等待、在製品、
      瓶頸轉移、一個點的改變如何沿著產線放大或被抵消；
    維度三「面：全廠與供應鏈」——再放大到全廠與上下游：能源、排程、庫存、客戶交期、碳排與供應商，
      說明「點」與「線」的做法在全廠層級的總效益或總代價。
  每個維度開頭的第一句台詞，要明確交代「從上一個尺度延伸到這一個尺度」，讓觀眾感覺是一路往外推，不是換題目。
  name 欄位固定寫成「點：…」「線：…」「面：…」，冒號後接本集的具體對象（例：「點：一台射出機的料管」）。
  每個維度都要包含恰好 3 個 beats（label 照寫）：
    beat A「現況與代價」：這個尺度上問題長什麼樣、每年大約損失多少錢（給估算式）
    beat B「第一性原理：質疑與刪除」：問「為什麼非得這樣？」拆到物理／成本／資料的根本限制；
      台詞要明確走過五步的前兩步：先「質疑」這個要求是誰訂的、再「刪除」不必要的部分
    beat C「欣晨解法：簡化・加速・自動化」：欣晨在這個尺度用哪一項產品或服務、做什麼，
      明說屬於五步的哪一步（簡化、加速或自動化，且只在前兩步做完之後），並給出這個尺度能省多少的預估
第四幕 金額預估與系統影響（約 2 分鐘，2 個 beats）：
  beat 1「解決金額預估」：把點、線、面的效益加總成一個區間（每家每年省多少、導入成本量級、多久回本），
    寫出估算式與假設；並說清楚什麼條件下不划算、不該做（門檻數字）。title 寫成「解決金額預估」
  beat 2「對系統的重大影響」：解決這個關鍵問題後，系統怎麼連鎖改變——良率、交期、產能、庫存、客戶信任、
    供應鏈地位；哪一個環節的改變最大、為什麼。title 寫成「對系統的重大影響」
第五幕 Outro 結語（約 50 秒，1 個 cta）：
  結語的順序是：用金句收束本集結論 → 請有同樣問題的觀眾聯絡欣晨做現場評估（一句，不推銷）
  → 邀請觀眾留言 → 最後一句自然地請觀眾訂閱頻道（例：「每十天我們拆一個最花錢的問題，想跟著拆就訂閱」，換成原創說法，不要用『按讚分享開啟小鈴鐺』這種套話）。
  一句濃縮全片核心的金句（例如精神類似「智慧製造的終點不是買最貴的機器人，而是敢不敢把現有的行業規矩歸零重來」，但要換成貼合今日主題的原創金句）；
  再加一個邀請觀眾留言互動的 CTA 問句（例如精神類似「你所在的產業，有哪些『大家都這麼做』的潛規則？留言告訴我們」，換成貼合今日主題的原創版本）。

請以 JSON 格式輸出，嚴格遵守以下結構。"dialogue" 都是陣列，每個元素是 {{"speaker":"A"或"B","line":"該句台詞"}}，
A/B 要交替來回（不是A講完全部再B講全部）。字數都是口語唸出的字數，不是書面字數：
{{
  "video_title": "影片主標題（18-28字）。標題是觀眾唯一的進入點，必須讓他在三秒內知道『看完我會得到什麼』。結構＝具體主題＋可驗證的結果或代價。只有好奇心、看不出效益的標題不合格。例：『IIoT 導入順序搞錯，三年白花錢：先接一個溫度點就夠』。反例：『工業物聯網，別從網路開始』（有懸念但不知道能學到什麼）、『淺談智慧製造』（兩者皆無）。不要用驚嘆號或『震驚』『必看』這類詞。",
  "problem_statement": "本集要解決的問題（14-28字，具體到現場：誰、哪裡、損失什麼。例：『換模後料管升溫 40 分鐘，整條線跟著停』）",
  "conclusion": "一句話結論：本集的解法（20-36字，例：『測漏方法依漏率決定，先質疑規格、刪掉無效保壓，最後才自動化』）",
  "savings_estimate": "預估可省的金額（30字以內，例：『每家每年約省 NT$800–1,500 萬，約 8 個月回本』），必須與第四幕的估算一致",
  "system_impact": "解決這個關鍵問題對整個系統的重大影響（30-50字）",
  "hook_source": "片頭問題與金額的出處（寫法見『資料來源』規則，例：[1] 或 估算：每家 1,500 萬 × 120 家）",
  "sources": [ {{"id": 1, "title": "報導或資料的標題", "publisher": "媒體或機構名稱（12字內）", "date": "YYYY-MM-DD", "url": "https://..."}} ],
  "hook_dialogue": [ {{"speaker":"A","line":"..."}}, {{"speaker":"B","line":"..."}}, ... ]  // 3-4 輪對話，總字數約200-230字（唸出約50-56秒）。第一句就講出 problem_statement 的問題
  ,
  "concept_beats": [
    {{ "title": "beat標題（12字內）", "icon": "{ICON_ENUM_HINT} 其中一個", "photo": "{PHOTO_ENUM_HINT} 其中一個的代號", "image_prompt": "英文，描述這段要搭配的畫面", "diagram": {{"type":"...","labels":["...","..."],"icons":["...","..."]}},
       "bullets": ["重點短句1（14-22字，要是讀得通的完整短句，不是關鍵字堆疊）","重點短句2（14-22字）"], "bullet_icons": ["圖示1","圖示2"], "source": "[1] 或 估算：… 或 原理",
       "dialogue": [ {{"speaker":"A","line":"..."}}, {{"speaker":"B","line":"..."}}, ... ] }}  // 總字數約200-230字（約50-56秒）
    // 正好 2 個，對應核心觀念 beat1、beat2
  ],
  "dimensions": [
    {{ "name": "點：本集的具體單機或工站（例：點：一台射出機的料管）", "icon": "{ICON_ENUM_HINT} 其中一個",
       "beats": [
         {{ "label": "現況與代價", "photo": "素材代號", "image_prompt": "英文畫面描述", "diagram": {{"type":"...","labels":[...],"icons":[...]}}, "bullets": ["...","..."], "bullet_icons": ["...","..."], "source": "...", "dialogue": [...] }},   // 總字數約155-180字（約38-44秒）
         {{ "label": "第一性原理：質疑與刪除", "photo": "素材代號", "image_prompt": "英文畫面描述", "diagram": {{"type":"...","labels":[...],"icons":[...]}}, "bullets": ["...","..."], "bullet_icons": ["...","..."], "source": "...", "dialogue": [...] }},
         {{ "label": "欣晨解法：簡化・加速・自動化", "photo": "素材代號", "image_prompt": "英文畫面描述", "diagram": {{"type":"...","labels":[...],"icons":[...]}}, "bullets": ["...","..."], "bullet_icons": ["...","..."], "source": "...", "dialogue": [...] }}
       ] }},
    {{ "name": "線：同一個案例放到整條產線（例：線：從料管到成型的整條射出產線）", "icon": "...", "beats": [ ... 同上 3 個 ... ] }},
    {{ "name": "面：同一個案例放到全廠與供應鏈（例：面：全廠能源與客戶交期）", "icon": "...", "beats": [ ... 同上 3 個 ... ] }}
  ],
  "reflection_beats": [
    {{ "title": "beat標題（12字內）", "icon": "{ICON_ENUM_HINT} 其中一個", "photo": "素材代號", "image_prompt": "英文畫面描述",
       "diagram": {{"type":"...","labels":[...],"icons":[...]}},
       "bullets": ["...","..."], "bullet_icons": ["...","..."], "source": "...", "dialogue": [...] }}  // 總字數約200-230字（約50-56秒）
    // 正好 2 個：title 依序為「解決金額預估」「對系統的重大影響」
  ],
  "outro_image_prompt": "英文畫面描述，給結語用的收束畫面",
  "outro_quote": "結尾金句（30字以內，原創、貼合今日主題，不是書面摘要而是一句可以被記住的話）",
  "outro_cta_question": "邀請觀眾留言互動的問句（30字以內，貼合今日主題）",
  "outro_dialogue": [ {{"speaker":"A","line":"..."}}, {{"speaker":"B","line":"..."}}, ... ]  // 3-4 輪，總字數約200-230字（約50-56秒），口語版的結語。順序：金句收束結論 → 請有同樣問題的觀眾聯絡欣晨做現場評估（一句）→ 邀請留言 → 邀請訂閱。不用唸出電話或網址，畫面會顯示聯絡資訊
  ,
  "key_points": ["本集重點1", "本集重點2", "..."],
  "sop_steps": ["步驟1", "步驟2", "..."],
  "benefits": ["效益1", "效益2", "..."],
  "fb_caption": "Facebook 貼文說明（300-400字）。這是觀眾滑過動態牆時唯一會先看到的文字，要能獨立成立。結構：第一行用一句反直覺的鉤子讓人停下來（不要寫「本集介紹…」這種開頭）；中段用 2-3 句說明這集拆解了什麼、觀眾會學到哪個可複用的思考工具；接著一句不推銷的可信度陳述（欣晨 30 年精密製造的實作視角）；最後用影片的互動問句邀請留言。專業、不說教、不用驚嘆號堆疊。\\n\\n#hashtag1 #hashtag2 #hashtag3 #hashtag4 #hashtag5"
}}

要求：
- 繁體中文，口語自然、像真人對話（這是要被語音合成唸出來的雙主持人台詞，不是書面文章）

── 先查資料，再動筆（這個節目必須與時俱進）──
你有網頁搜尋工具。動筆前**先針對今日主題搜尋 2-4 次**，弄清楚：
  - 這個技術在最近一兩年的實際進展、成熟度、普及程度
  - 有沒有具體、可查證的案例、數據或價格水準
  - 業界現在真正在爭論或踩雷的點是什麼
觀眾是製造業從業者，他們分辨得出「教科書式的通論」和「真的在追這個領域的人」。
搜尋到的內容要融進論證裡，不要只是把新聞唸一遍。
查不到可靠資料的主張，就改用物理與成本推理，不要硬掰。

── 事實準確性（最高優先，違反會毀掉整個頻道的可信度）──
這支影片會以欣晨工業的名義公開發布。捏造的數據一旦被同業指出來，傷害遠大於內容無聊。
- 數字優先來自剛剛搜尋到的可查證來源；查得到就給精確值，查不到才退回數量級
- **不確定就不要給精確數字**。改用數量級、比例或推理式表述
  （「從數十個零件變成個位數」「能耗大概是原本的幾分之一」），不要編造「降低 37.2%」這種假精確
- **絕對不要把查不到的數據掛在具名公司上**（不可出現「台積電良率提升 23.7%」這類虛構統計）
- 說服力要來自**物理與成本的推理過程**，不是來自統計數字的堆砌——
  這正是第一性原理的精神：能從物理推導出來的結論，不需要引用別人的數據來背書
- 涉及不確定的推估時，讓主持人明說這是推估（「保守估計」「量級上大概是」）
- dimensions 陣列必須正好 3 組，且每組 beats 必須正好 3 個，依序是「傳統做法／第一性原理拆解／智慧製造應用」
- icon 欄位只能從這些選一個：{ICON_ENUM_HINT}，要挑視覺上貼切的
- photo 欄位只能填這些代號之一：{PHOTO_ENUM_HINT}（這是生圖失敗時的備援，仍要填）
- image_prompt 是這段的專屬畫面描述，**用英文寫**，20-35 個字，要點：
  * 直接描述「鏡頭裡看到什麼」的具體工業場景，呼應該段台詞在講的事
  * 只描述主體與環境，不要寫風格、打光、色調（全片統一套用，不用你指定）
  * 畫面中不要有任何文字、標誌、招牌
  * 例：an empty legacy factory floor with idle CNC machines and stacked work-in-process pallets
  * 每段的畫面要有差異，不要每段都是同一種機械手臂特寫
- diagram 是這段的「圖解動畫」，**每一個 beat 都必須有**（核心觀念、三個維度、反思共 13 段，不可填 null）。
  觀眾多半不是工程師：要讓一般人只看圖解也能懂這段在講什麼，這是本節目的教學核心。
  畫面上圖解的元素會**依 labels 的順序逐一出現**，時間對齊台詞——所以 labels 的順序必須和台詞講到它們的順序一致，
  台詞也要真的依序講到每一個標籤（例：先講「質疑」，再講「刪除」）。格式為
  {{"type":"類型","labels":["標籤1","標籤2",...],"icons":["圖示1","圖示2",...]}}，可用類型：
{DIAGRAM_HINT}
  依內容挑最能讓人一眼看懂的類型：講數量差距（時間、成本、零件數、良率）一定用 bars 並給具體數值；
  講先後步驟或因果用 flow；講回饋改善用 loop；講架構用 layers；講迷思與反轉用 compare。
  文字也要有圖解：每段的 bullet_icons **必填**，長度與 bullets 相同，每條重點配一個意思最貼切的圖示
  （例：成本 payments、時間 timer、良率 verified、設備 precision_manufacturing、漏液 water_drop），從同一份清單挑。
  bullets 裡的關鍵數字（金額、時間、比例、數量）要寫出來，畫面會用紅色粗體標示。
  icons **必填**，長度與 labels 相同，每個從下列圖示名稱挑一個和該標籤意思最貼切的（原文照抄）：
  {", ".join(ICON_CHOICES)}
  標籤規則：每個標籤 4-10 個字、用一般人聽得懂的白話（避免縮寫與術語；非用不可時加上白話，例「OPC UA 共通語言」），
  是名詞或動作短語，不要寫整句話；bars 類型的每個標籤寫成「名稱|數值」，例如 "傳統沖壓焊接|70 個零件"。
  圖解必須和該段 bullets 與台詞講的是同一件事，不要另起爐灶。
- 資料來源（觀眾判斷可不可信的依據，畫面每一頁的頁尾都會標出處，片尾列出完整清單）：
  * sources：本集實際引用到的資料。角度提示裡的「參考報導 [n]」有用到就照原編號列入；
    你自己搜尋到並引用的資料接著往下編號。url 必須是搜尋結果裡真的出現過的網址，原文照抄，不可自己組；
    沒有搜尋到的資料不可列入（系統會比對搜尋紀錄，對不上的整則刪除，引用它的段落就沒有出處）
  * 每段的 source 寫這段 bullets 與台詞裡數字的出處，三種寫法擇一：
    「[2]」或「[1][3]」＝來自 sources 的編號；
    「估算：每家 1,500 萬 × 120 家」＝自己推算的，冒號後寫估算式（30 字內）；
    「原理」＝這段只講物理或流程原理、沒有引用外部數字
  * hook_source 寫法相同，標的是片頭的問題與金額
  * 台詞引用外部數據時，自然帶出是誰說的（「根據經濟部的統計」），不要唸網址或編號
- key_points / sop_steps / benefits 是影片說明欄的骨幹，要能**脫離影片獨立閱讀**，
  讓沒看完影片的人光讀說明也學得到東西（說明欄會被搜尋索引，是引流的關鍵）：
  * key_points：5-10 條本集重點。每條 20-40 字，是完整的陳述句，要帶具體的量級或條件，
    不要寫「導入 IIoT 很重要」這種廢話。順序照影片推進。
  * sop_steps：5-8 個「明天就能開始做」的執行步驟，**必須依照馬斯克五步演算法的順序**
    （質疑→刪除→簡化→加快→自動化），不要一開頭就叫人買設備。每條 25-50 字，要有明確的動作與
    可驗收的產出（例如「先挑一台稼動率最低的機台，只接一個溫度點，連續記錄兩週」）。
    不要寫成抽象原則，要寫成一個廠務主管看得懂、能排進行程的動作。
  * benefits：3-5 條執行後的實際效益。要講清楚「省到什麼、省多少量級、多久看得到」，
    無法量化時就講可驗證的狀態改變，不要寫「提升競爭力」這種無法檢驗的話。
- 欣晨工業的置入規則見前述【行銷目標】：第二幕不提；第三幕每個 beat C 是欣晨的解法；只能用清單上的產品與服務，不可捏造客戶、案例或成效數字
- 只輸出JSON，不要前言說明"""

    last_err = None
    feedback = ""
    for attempt in range(1, SCRIPT_RETRIES + 1):
        spent = sum(SCRIPT_COST_USD)
        if attempt > 1 and spent + 1.3 > RUN_BUDGET_USD:
            alert(f"腳本重寫已花 US${spent:.2f}，再試一次會超過單次上限 US${RUN_BUDGET_USD:.2f}，本週停止。"
                  f"最後一次不合格的原因：{str(last_err)[:150]}")
            raise RuntimeError(f"已達單次花費上限（US${spent:.2f}），停止重試：{last_err}")
        # 腳本決定整支影片的教育價值與行銷品質，是最值得投資的一環。
        # 相對於生圖成本（約 $0.47/支），換上最強模型每支只多約 $0.12。
        # Opus 5.5 思考永遠開啟，effort 預設是 medium，這裡明確拉到 high；
        # 思考 token 會計入 max_tokens，所以改用串流並放寬上限，避免 JSON 被截斷。
        # 開放網頁搜尋，讓每一集都能接上該主題的當下發展，而不是只複述
        # 訓練資料裡的通論。這也讓「數字要有根據」從靠記憶變成可查證。
        with ac.messages.stream(
            model=SCRIPT_MODEL,
            max_tokens=32000,
            output_config={"effort": "high"},
            # 搜尋迴圈每一步都會重讀整段提示與先前的搜尋結果，2026-11-12 實測
            # 單次輸入達 25–29 萬 token，佔花費一半以上。開啟快取讓重讀部分以
            # 快取價計費；實際命中與否看 _log_script_cost 印出的 cache 欄位。
            cache_control={"type": "ephemeral"},
            tools=[{"type": "web_search_20260209", "name": "web_search",
                    "max_uses": WEB_SEARCH_MAX_USES}],
            messages=[{"role": "user", "content": prompt + feedback}],
        ) as stream:
            msg = stream.get_final_message()
        _log_script_cost(msg, attempt)

        if msg.stop_reason == "max_tokens":
            last_err = "輸出被 max_tokens 截斷，JSON 不完整"
            print(f"   ⚠️  腳本生成第 {attempt}/{SCRIPT_RETRIES} 次：{last_err}")
            feedback = "\n\n【上次失敗】輸出過長被截斷，請縮短台詞總字數後重新輸出完整 JSON。"
            continue

        raw = extract_script_json(msg)
        try:
            script = json.loads(raw)
            validate_script(script)
            return filter_sources(script, msg)
        except (json.JSONDecodeError, ValueError) as e:
            last_err = e
            print(f"   ⚠️  腳本生成第 {attempt}/{SCRIPT_RETRIES} 次不合格：{e}")
            # 盲目重試只會再寫出一份同樣的腳本，必須告訴它哪裡不合格
            feedback = f"\n\n【上次失敗的原因，請針對這點修正後重新輸出】\n{e}"

    raise RuntimeError(f"腳本連續 {SCRIPT_RETRIES} 次不合格：{last_err}")

def iter_dialogues(script):
    """依播放順序走訪每一段對話（hook → 核心觀念 → 三維度 → 反思 → outro）"""
    yield script["hook_dialogue"]
    for beat in script["concept_beats"]:
        yield beat["dialogue"]
    for dim in script["dimensions"]:
        for beat in dim["beats"]:
            yield beat["dialogue"]
    for beat in script["reflection_beats"]:
        yield beat["dialogue"]
    yield script["outro_dialogue"]

def estimate_script_seconds(script):
    """用台詞字數粗估成片長度（含每段對話之間的停頓）"""
    total = 0.0
    for dialogue in iter_dialogues(script):
        chars = sum(len(str(t["line"]).strip()) for t in dialogue)
        rate = CHARS_PER_SEC_BY.get(ACTIVE_TTS["provider"], CHARS_PER_SEC)
        total += chars / rate + DIALOGUE_GAP * max(len(dialogue) - 1, 0)
    return total

def _check_dialogue(dialogue, where):
    if not isinstance(dialogue, list) or not dialogue:
        raise ValueError(f"{where}：dialogue 必須是非空陣列")
    for turn in dialogue:
        if not isinstance(turn, dict) or "speaker" not in turn or "line" not in turn:
            raise ValueError(f"{where}：每則對話需含 speaker 與 line")
        if turn["speaker"] not in HOST_VOICES:
            raise ValueError(f"{where}：speaker 只能是 A 或 B，收到 {turn['speaker']!r}")
        if not str(turn["line"]).strip():
            raise ValueError(f"{where}：line 不可為空（空字串無法配音）")

def normalize_assets(script):
    """把 photo 欄位補齊並正規化

    素材只有幾張，Claude 偶爾會填錯或漏填；這種小事不值得讓整支長片重跑，
    所以就地回退成輪流取用，確保每張章節卡都有圖。
    """
    fallback = iter(ASSET_KEYS * 40)
    def fix(beat):
        if beat.get("photo") not in ASSETS:
            beat["photo"] = next(fallback)
    for beat in script["concept_beats"]:
        fix(beat)
    for dim in script["dimensions"]:
        for beat in dim["beats"]:
            fix(beat)
    for beat in script["reflection_beats"]:
        fix(beat)

# 馬斯克五步演算法的辨識詞。只用來檢查「順序」，不是檢查用字，
# 所以每一步收錄多種常見說法。
MUSK_STEPS = [
    ("質疑要求", ("質疑", "誰訂的", "為什麼要", "問清楚", "挑戰假設", "憑什麼")),
    ("刪除",     ("刪除", "刪掉", "砍掉", "拿掉", "移除", "去掉", "取消")),
    ("簡化",     ("簡化", "優化", "精簡")),
    ("加快速度", ("加快", "加速", "縮短", "提速")),
    ("自動化",   ("自動化", "自動執行", "機械手臂", "無人化")),
]


def _all_dialogue(script, include_outro=True):
    """把整支腳本的台詞攤平成 (位置標籤, 文字) 清單

    每則台詞是 {"speaker": ..., "line": ...} 字典。不能寫成
    `for who, text in dialogue`——對字典解包拿到的是鍵名，
    整支腳本會變成一串 "line line line"，檢查全部失準。
    """
    def lines(dialogue):
        return [str(t.get("line", "")) for t in (dialogue or []) if isinstance(t, dict)]

    out = [("hook", t) for t in lines(script.get("hook_dialogue"))]
    for i, b in enumerate(script.get("concept_beats", []), 1):
        out += [(f"concept{i}", t) for t in lines(b.get("dialogue"))]
    for d, dim in enumerate(script.get("dimensions", []), 1):
        for j, b in enumerate(dim.get("beats", []), 1):
            out += [(f"dim{d}.{j}", t) for t in lines(b.get("dialogue"))]
    for i, b in enumerate(script.get("reflection_beats", []), 1):
        out += [(f"reflect{i}", t) for t in lines(b.get("dialogue"))]
    if include_outro:
        out += [("outro", t) for t in lines(script.get("outro_dialogue"))]
    return out


def _check_first_principles(script):
    """核心論述必須真的用第一性原理，不是只在標題提一次

    節目的賣點就是這個。如果整支片只是案例介紹、沒有「把問題拆回
    物理與成本的本質」這個動作，那它和市面上的智慧製造介紹沒有差別。
    """
    body = " ".join(t for _, t in _all_dialogue(script))
    marks = ("第一性原理", "本質", "物理極限", "理論下限", "拆回", "根本限制")
    if not any(m in body for m in marks):
        raise ValueError(
            "整支腳本找不到第一性原理的論述痕跡（第一性原理／本質／物理極限／理論下限）。"
            "核心觀念段必須明確示範「把問題拆回物理與成本的本質」，不是只做案例介紹。")

    # 對照組：有沒有點出「類比推理」這個要被取代的思路
    contrast = ("類比", "別人", "業界慣例", "同業", "大家都", "照抄", "跟著做", "慣例")
    if not any(m in body for m in contrast):
        raise ValueError(
            "腳本沒有點出「類比推理」這個對照組。第一性原理的說服力來自對比——"
            "要先講清楚多數人用的是「別人這樣做所以我也這樣做」，再示範拆解。")


def _check_hsinchan_placement(script):
    """欣晨的解決方案要出現在第三幕的解法裡，但第二幕的原理拆解不能提

    2026-12-15 使用者指定：影片就是欣晨的智慧製造解決方案。第三幕每個尺度的
    beat C 是欣晨的解法；第二幕「為什麼會發生」維持純粹的第一性原理，
    原理站得住，後面的解法才可信。
    """
    lines = _all_dialogue(script)
    bad = [tag for tag, text in lines if tag.startswith("concept") and "欣晨" in text]
    if bad:
        raise ValueError(f"第二幕（{'、'.join(bad[:3])}）提到了欣晨；「為什麼會發生」要純粹講原理，"
                         "欣晨的解法放在第三幕每個維度的 beat C")
    solved = {tag.split(".")[0] for tag, text in lines
              if tag.startswith("dim") and tag.endswith(".3") and "欣晨" in text}
    if len(solved) < 2:
        raise ValueError("第三幕的 beat C（欣晨解法）至少要有兩個尺度明確說出欣晨用哪一項產品或服務解決，"
                         f"目前只有 {len(solved)} 個")


def _normalize_sop_order(script):
    """sop_steps 只是排錯順序時直接依五步重排，不必花 US$1 整支重寫

    每條依「最早出現的步驟關鍵詞」歸類；看不出步驟的條目跟著前一條走。
    穩定排序，同一步內維持原本先後。2026-12-15 測試就因為「加速」排在「簡化」前面
    整支重寫，又撞到花費上限，那一集因此沒做出來。
    """
    steps = [str(s) for s in (script.get("sop_steps") or [])]
    if len(steps) < 2:
        return
    cats, prev = [], 0
    for s in steps:
        hits = [(s.find(w), idx) for idx, (_, words) in enumerate(MUSK_STEPS) for w in words if w in s]
        prev = min(hits)[1] if hits else prev
        cats.append(prev)
    order = sorted(range(len(steps)), key=lambda i: (cats[i], i))
    if order != list(range(len(steps))):
        script["sop_steps"] = [script["sop_steps"][i] for i in order]
        print("   ↕️  sop_steps 依五步順序重排（不必重寫腳本）")


def _check_musk_order(script):
    """檢查 sop_steps 是否依照馬斯克五步演算法排列

    提示詞要求了順序，但要求不等於產出照做。最該防的失誤是
    「直接從第 5 步開始」——那正是本節目反覆批評的事，自己卻犯，
    說服力會整個垮掉。

    只檢查相對順序，不檢查用字，也不要求五步全部出現：
    短篇 SOP 合理地可能只涵蓋其中幾步。
    """
    steps = script.get("sop_steps") or []
    text = [str(s) for s in steps]

    # 每一步第一次出現在第幾條 sop_step
    pos = {}
    for idx, (name, words) in enumerate(MUSK_STEPS):
        for i, s in enumerate(text):
            if any(w in s for w in words):
                pos[idx] = i
                break

    if len(pos) < 2:
        raise ValueError(
            "sop_steps 看不出馬斯克五步演算法的痕跡（質疑→刪除→簡化→加快→自動化）。"
            "請依這五步的順序重寫執行步驟，先質疑與刪除，最後才談自動化。")

    found = sorted(pos.items())
    for (a_idx, a_pos), (b_idx, b_pos) in zip(found, found[1:]):
        if b_pos < a_pos:
            raise ValueError(
                f"sop_steps 的順序不對：「{MUSK_STEPS[b_idx][0]}」出現在第 {b_pos + 1} 條，"
                f"卻排在「{MUSK_STEPS[a_idx][0]}」（第 {a_pos + 1} 條）之前。"
                "五步演算法有嚴格先後，必須是 質疑→刪除→簡化→加快→自動化。")

    # 最該防的單一失誤：還沒質疑與刪除就先講自動化
    auto = pos.get(4)
    if auto is not None:
        earlier = [pos[i] for i in (0, 1) if i in pos]
        if earlier and auto <= min(earlier):
            raise ValueError(
                f"sop_steps 第 {auto + 1} 條就談自動化，但質疑與刪除還沒出現。"
                "本節目的核心主張正是「不要從第 5 步開始」，執行步驟不能自己違反。")


SHORT_PARTS = ["problem", "benefit", "step1", "step2", "step3"]
SHORT_TAGS = [name for name, _ in MUSK_STEPS]   # 質疑要求、刪除、簡化、加快速度、自動化


def _short_tag_index(tag):
    for i, (name, words) in enumerate(MUSK_STEPS):
        if tag in (name, name[:2]) or tag in words:
            return i
    return None


def _check_short(script):
    """Shorts 腳本：問題 → 效益 → 三個依五步順序的步驟"""
    sh = script.get("short")
    if not isinstance(sh, dict):
        raise ValueError("缺少 short（Shorts 短片腳本）")
    for k in ("problem", "benefit", "steps", "dialogue"):
        if not sh.get(k):
            raise ValueError(f"short 缺少 {k}")
    steps = sh["steps"]
    if len(steps) != 3:
        raise ValueError(f"short.steps 必須正好 3 個，收到 {len(steps)}")
    idx = [_short_tag_index(str(s.get("tag", ""))) for s in steps]
    if None in idx:
        raise ValueError("short.steps 的 tag 只能是 質疑／刪除／簡化／加快／自動化")
    if idx != sorted(idx):
        raise ValueError("short.steps 順序不對，必須依 質疑→刪除→簡化→加快→自動化 排列")
    if idx[0] == 4:
        raise ValueError("short.steps 不能從自動化開始")
    _check_dialogue(sh["dialogue"], "short.dialogue")
    parts = [t.get("part") for t in sh["dialogue"]]
    if any(p not in SHORT_PARTS for p in parts):
        raise ValueError("short.dialogue 的 part 只能是 problem／benefit／step1／step2／step3")
    order = [SHORT_PARTS.index(p) for p in parts]
    if order != sorted(order) or set(parts) != set(SHORT_PARTS):
        raise ValueError("short.dialogue 必須依 問題→效益→step1→step2→step3 排列，且每段都要有")
    chars = sum(len(t["line"]) for t in sh["dialogue"])
    if not 150 <= chars <= 270:
        raise ValueError(f"short.dialogue 總字數 {chars}，應為 190-240 字（約 45-56 秒）")
    if any("欣晨" in t["line"] for t in sh["dialogue"]):
        raise ValueError("short 不要提到欣晨，導向完整版即可")


def validate_script(script, check_length=True, check_content=True):
    """上線前先驗證腳本結構

    配音與算圖要跑數十分鐘，結構錯誤必須在這裡就擋下來，
    而不是等到跑了一半才拋 KeyError。
    """
    for key in ("video_title", "hook_dialogue", "concept_beats", "dimensions",
                "reflection_beats", "outro_quote", "outro_cta_question",
                "outro_dialogue", "fb_caption", "key_points", "sop_steps", "benefits"):
        if not script.get(key):
            raise ValueError(f"腳本缺少必要欄位：{key}")

    _check_dialogue(script["hook_dialogue"], "hook_dialogue")
    _check_dialogue(script["outro_dialogue"], "outro_dialogue")

    for name in ("concept_beats", "reflection_beats"):
        beats = script[name]
        if not isinstance(beats, list) or len(beats) != 2:
            raise ValueError(f"{name} 必須正好 2 個 beat，收到 {len(beats) if isinstance(beats, list) else type(beats)}")
        for i, beat in enumerate(beats, 1):
            for key in ("title", "bullets", "dialogue"):
                if not beat.get(key):
                    raise ValueError(f"{name}[{i}] 缺少 {key}")
            _check_dialogue(beat["dialogue"], f"{name}[{i}]")

    dims = script["dimensions"]
    if not isinstance(dims, list) or len(dims) != 3:
        raise ValueError(f"dimensions 必須正好 3 組，收到 {len(dims) if isinstance(dims, list) else type(dims)}")
    for d, dim in enumerate(dims, 1):
        if not dim.get("name") or not isinstance(dim.get("beats"), list):
            raise ValueError(f"dimensions[{d}] 缺少 name 或 beats")
        if len(dim["beats"]) != 3:
            raise ValueError(f"dimensions[{d}]（{dim.get('name')}）必須正好 3 個 beat，收到 {len(dim['beats'])}")
        for j, beat in enumerate(dim["beats"], 1):
            for key in ("label", "bullets", "dialogue"):
                if not beat.get(key):
                    raise ValueError(f"dimensions[{d}].beats[{j}] 缺少 {key}")
            _check_dialogue(beat["dialogue"], f"dimensions[{d}].beats[{j}]")

    normalize_assets(script)

    # 內容檢查與片長檢查同一個目的：約束 Claude 的產出符合節目要求。
    # 用現成腳本測試流程時不適用。
    if check_content:
        # 開場先講要解決的問題；三個維度是同一個案例由點、線到面往外擴
        ps = str(script.get("problem_statement", "")).strip()
        if not (8 <= len(ps) <= 40):
            raise ValueError("problem_statement（本集要解決的問題）缺少或長度不對，需 14-28 字、具體到現場")
        # 結論先說：開場要拿得出一句話解法與預估金額
        for key, name in (("conclusion", "一句話結論"), ("savings_estimate", "預估可省金額")):
            if len(str(script.get(key, "")).strip()) < 8:
                raise ValueError(f"缺少 {key}（{name}）；開場要先講結論與能省多少錢")
        # 圖解動畫是教學核心：13 段至少 10 段要有合法圖解（少數幾段退回照片，不值得整支重寫）
        beats = (script["concept_beats"] + [b for d in script["dimensions"] for b in d["beats"]]
                 + script["reflection_beats"])
        n_diag = sum(diagrams.element_count(b.get("diagram")) >= 2 for b in beats)
        if n_diag < 10:
            raise ValueError(f"只有 {n_diag}/{len(beats)} 段有合法的 diagram；每段都要有圖解，"
                             "labels 2-5 個、type 為 flow/loop/layers/compare/bars")
        scales = [str(d.get("name", "")).strip()[:1] for d in script["dimensions"]]
        if scales != ["點", "線", "面"]:
            raise ValueError("三個維度的 name 必須依序以「點：」「線：」「面：」開頭，"
                             f"同一個案例由單機、產線擴到全廠，收到：{[d.get('name') for d in script['dimensions']]}")
        _check_first_principles(script)
        _check_hsinchan_placement(script)
        _normalize_sop_order(script)
        _check_musk_order(script)
        # short 不在這裡擋：它不合格不值得重生整支腳本（每次約 US$2），
        # 主流程會改用開場 Hook 做短片。

    # 片長檢查的目的是約束 Claude 的產出；用現成腳本測試流程時不適用
    est = estimate_script_seconds(script)
    # Azure 可以用語速吸收略長的腳本，上限放寬到加速後仍落在 15 分鐘內
    # 其他來源的粗估已依實測語速校正，上限貼近 15 分鐘（留 12 秒誤差）
    est_max = (TARGET_MAX_SEC * (1 + MAX_SPEEDUP_PCT / 100)
               if ACTIVE_TTS["provider"] == "azure" else TARGET_MAX_SEC + 12)
    if check_length and not (SCRIPT_EST_MIN <= est <= est_max):
        raise ValueError(
            f"腳本粗估片長 {est/60:.1f} 分鐘，超出可接受範圍 "
            f"{SCRIPT_EST_MIN/60:.1f}-{est_max/60:.1f} 分鐘"
        )


def speedup_for(est):
    """粗估超過 15 分鐘時，回傳讓成片回到 15 分鐘內所需的加速百分比（Azure 才用）"""
    limit = TARGET_MAX_SEC - 10
    if ACTIVE_TTS["provider"] != "azure" or est <= limit:
        return 0
    return min(MAX_SPEEDUP_PCT, math.ceil((est / limit - 1) * 100))

# ── 語音旁白（雙主持人對話）──────────────────────────────────────────────────
def _tts_edge(text, voice, out_path):
    """edge-tts：微軟 Azure 官方台灣中文語音，母語腔調"""
    import asyncio, edge_tts

    async def _run():
        await edge_tts.Communicate(text, voice).save(str(out_path))

    asyncio.run(_run())


def _tts_azure(text, voice, out_path):
    """Azure 語音服務 REST API：與 edge-tts 相同的台灣中文語音，正式端點"""
    from xml.sax.saxutils import escape
    body = escape(text)
    if SPEECH_RATE_PCT:
        body = f"<prosody rate='+{SPEECH_RATE_PCT}%'>{body}</prosody>"
    ssml = (f"<speak version='1.0' xml:lang='zh-TW'>"
            f"<voice name='{voice}'>{body}</voice></speak>")
    resp = requests.post(
        f"https://{AZURE_SPEECH_REGION}.tts.speech.microsoft.com/cognitiveservices/v1",
        headers={
            "Ocp-Apim-Subscription-Key": AZURE_SPEECH_KEY,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
            "User-Agent": "hsinchan-video",
        },
        data=ssml.encode("utf-8"),
        timeout=60,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Azure TTS HTTP {resp.status_code}：{resp.text[:160]}")
    Path(out_path).write_bytes(resp.content)


# gpt-4o-mini-tts 可以用文字指示語氣；兩位主持人各自一段
TTS_STYLE = {
    "A": ("用台灣口音的華語，像兩位工程師在咖啡廳聊天那樣自然地說話。聲音沉穩、溫暖、略帶磁性，"
          "語調有起伏但不誇張，偶爾放慢強調重點，不要播音腔、不要朗讀感。"),
    "B": ("用台灣口音的華語，像一位聰明好奇的節目搭檔在自然對話。聲音溫暖清亮，"
          "追問時語氣真誠，不要播音腔、不要朗讀感。"),
}


def _tts_openai(text, voice, out_path):
    """OpenAI TTS：gpt-4o-mini-tts 依語氣指示配音；舊型號 tts-1 系列不支援指示，改用語速參數"""
    from openai import OpenAI
    kwargs = dict(model=TTS_MODEL, voice=voice, input=text, response_format="mp3")
    if TTS_MODEL.startswith("tts-1"):
        kwargs["speed"] = TTS_SPEED
    else:
        host = "B" if voice == VOICES["openai"]["B"] else "A"
        kwargs["instructions"] = TTS_STYLE[host]
    resp = OpenAI(api_key=os.environ["OPENAI_API_KEY"]).audio.speech.create(**kwargs)
    Path(out_path).write_bytes(resp.read())


# 中途改用備援的句子，收工時一併回報，方便判斷 edge-tts 是否該整個換掉
TTS_FALLBACK_LINES = []

# 需要人處理的狀況。工作流程結束時若有內容，會開一張 GitHub issue，GitHub 會寄信通知。
# 只放「影片照常發布、但品質或觸及打了折扣」的事：整支失敗時工作流程本身會失敗並寄信。
ALERTS = []


def alert(msg):
    ALERTS.append(msg)


def synthesize_line(text, voice, out_path, retries=TTS_RETRIES):
    """生成單句語音

    單次執行要發約 50 次請求，偶發網路失敗屬正常；
    這裡逐次退避重試，避免一句失敗就讓整個長片流程報銷。
    來源由 ACTIVE_TTS 決定，整支影片一致，不會中途換聲線。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("旁白台詞為空，無法配音")

    provider = ACTIVE_TTS["provider"]
    fn = {"azure": _tts_azure, "edge": _tts_edge}.get(provider, _tts_openai)
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            fn(text, voice, out_path)
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                return
            last_err = RuntimeError("TTS 回傳空音檔")
        except Exception as e:          # noqa: BLE001 — 任何網路/協定錯誤都值得重試
            last_err = e
        if attempt < retries:
            wait = TTS_BACKOFF * attempt
            print(f"   ⚠️  配音失敗（第 {attempt}/{retries} 次）：{last_err} — {wait}秒後重試")
            time.sleep(wait)

    # 同一來源連續失敗代表不是偶發網路問題。改用備援把這句補起來，
    # 整支影片才不會因為一句話報銷——一句聲線不同，遠優於當週沒有影片。
    if provider != "openai":
        print(f"   ⚠️  {provider} 連續 {retries} 次失敗，這句改用 OpenAI 備援")
        try:
            _tts_openai(text, VOICES["openai"].get(
                "A" if voice == VOICES[provider]["A"] else "B"), out_path)
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                TTS_FALLBACK_LINES.append(text[:30])
                return
        except Exception as e:                  # noqa: BLE001
            last_err = e

    raise RuntimeError(f"配音連續 {retries} 次失敗：{last_err}")

def make_silence_clip(duration, out_path):
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
           "-t", f"{duration}", "-q:a", "9", "-acodec", "libmp3lame", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"靜音片段生成失敗：{result.stderr[-500:]}")

def synthesize_dialogue(dialogue, tmp_dir, tag):
    """把一段 A/B 交替台詞合成為一個連續音檔（逐句配音＋靜音間隔串接）"""
    silence_path = tmp_dir / "_silence.mp3"
    if not silence_path.exists():
        make_silence_clip(DIALOGUE_GAP, silence_path)

    line_paths = []
    for k, turn in enumerate(dialogue):
        voice = HOST_VOICES.get(turn["speaker"], HOST_VOICES["A"])
        line_path = tmp_dir / f"{tag}_line{k}.mp3"
        synthesize_line(turn["line"], voice, line_path)
        line_paths.append(line_path)

    list_file = tmp_dir / f"{tag}_dlist.txt"
    with open(list_file, "w", encoding="utf-8") as f:
        for k, p in enumerate(line_paths):
            f.write(f"file '{p.resolve().as_posix()}'\n")
            if k < len(line_paths) - 1:
                f.write(f"file '{silence_path.resolve().as_posix()}'\n")

    out_path = tmp_dir / f"{tag}_dialogue.mp3"
    cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"對話音檔串接失敗：{result.stderr[-800:]}")

    # 逐句配音的副產物：每句的實際長度已知，字幕時間軸可以精確算出來，
    # 不必靠語音辨識回推。這裡回傳相對於本段開頭的 (起, 迄, 台詞)。
    cues, t = [], 0.0
    for k, (turn, lp) in enumerate(zip(dialogue, line_paths)):
        dur = get_audio_duration(lp)
        cues.append((t, t + dur, turn["line"].strip()))
        t += dur + (DIALOGUE_GAP if k < len(line_paths) - 1 else 0)
    return out_path, cues

def get_audio_duration(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    return float(result.stdout.strip())

# ── 影片生成 ─────────────────────────────────────────────────────────────────
# 圖解逐步出現的轉場：流程由上往下長出來、層級由下往上疊、長條由左往右長
REVEAL_TRANSITION = {"flow": "wipedown", "layers": "wipeup", "bars": "wiperight",
                     "loop": "fade", "compare": "fade"}
REVEAL_XF = 0.6     # 每個元素出現的轉場秒數


def reveal_times(cue_starts, n, duration):
    """n 個狀態的切換時間：第 k 個元素在講到它的那句台詞開頭出現

    台詞句數與元素數不一定相等，按比例對應；相鄰切換至少隔 1.5 秒，
    最後一個元素不晚於片段結束前 2.5 秒，觀眾才有時間看。
    """
    L = max(len(cue_starts), 1)
    times = [0.0]
    for k in range(1, n):
        t = cue_starts[min(round(k * L / n), L - 1)] if cue_starts else duration * k / n
        t = max(t, times[-1] + 1.5)
        times.append(min(t, duration - 2.5 - (n - 1 - k) * 1.5))
    return [max(t, 0.0) for t in times]


def mention_times(labels, cues, duration):
    """每個圖解元素在台詞「講到它」的那一刻出現

    逐行切換太慢：一句台詞常有 10-15 秒，圖解第一格會空著很久。這裡在台詞裡找
    每個標籤的關鍵詞（「質疑：40 分鐘…」取冒號前的「質疑」；長條圖取「|」前的名稱），
    依它在那一句裡的字元位置換算成時間。找不到的元素按比例補上，最後再保證遞增與間隔。
    """
    n = len(labels)
    found = []
    line_i, char_i = 0, 0
    for lab in labels:
        name = str(lab).split("|")[0]
        key = re.split(r"[：:，,（(]", name)[0].strip() or name.strip()
        keys = [k for k in (key, key[:4], key[:2]) if len(k) >= 2]
        t = None
        for li in range(line_i, len(cues)):
            a, b, text = cues[li]
            start = char_i if li == line_i else 0
            pos = next((p for p in (text.find(k, start) for k in keys) if p >= 0), -1)
            if pos >= 0:
                t = a + (b - a) * pos / max(len(text), 1)
                line_i, char_i = li, pos + 1
                break
        found.append(t)
    times = []
    for k, t in enumerate(found):
        if k == 0:
            t = 0.0                                   # 第一個元素跟著畫面一起出現
        elif t is None:
            t = duration * 0.75 * k / max(n - 1, 1)   # 找不到就在前四分之三平均分配
        times.append(t)
    out = [0.0]
    for k in range(1, n):
        t = max(times[k], out[-1] + 1.2)
        out.append(min(t, duration - 2.5 - (n - 1 - k) * 1.2))
    return [max(t, 0.0) for t in out]


def render_segment_states(states, transition, times, audio_path, duration, out_path):
    """多張狀態畫面依時間切換（xfade 轉場）＋旁白 → 一段影片

    有動畫的段落不再疊 Ken Burns 縮放：畫面已經在動，再放大只會讓圖解邊緣被裁掉。
    """
    n = len(states)
    inputs, chain = [], []
    for i, sp in enumerate(states):
        start = times[i]
        end = times[i + 1] + REVEAL_XF if i + 1 < n else duration
        inputs += ["-loop", "1", "-framerate", str(VIDEO_FPS), "-t", f"{max(end - start, 0.1):.3f}", "-i", str(sp)]
        chain.append(f"[{i}:v]format=yuv420p,setsar=1[v{i}]")
    prev = "v0"
    for i in range(1, n):
        out = f"x{i}"
        chain.append(f"[{prev}][v{i}]xfade=transition={transition}:duration={REVEAL_XF}"
                     f":offset={times[i]:.3f}[{out}]")
        prev = out
    fade_out = max(duration - CLIP_FADE, 0)
    chain.append(f"[{prev}]fade=in:st=0:d={CLIP_FADE},fade=out:st={fade_out:.2f}:d={CLIP_FADE},"
                 f"trim=duration={duration:.3f}[vout]")
    chain.append(f"[{n}:a]afade=in:st=0:d={CLIP_FADE},afade=out:st={fade_out:.2f}:d={CLIP_FADE}[aout]")
    cmd = ["ffmpeg", "-y", *inputs, "-i", str(audio_path),
           "-filter_complex", ";".join(chain), "-map", "[vout]", "-map", "[aout]",
           "-t", f"{duration:.2f}",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(VIDEO_FPS),
           "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg 動畫片段合成失敗：{result.stderr[-800:]}")


def render_segment_clip(image_path, audio_path, duration, out_path):
    """單張靜圖 + 旁白音檔 → 一段帶 Ken Burns 緩慢放大效果的影片片段"""
    frames = max(int(duration * VIDEO_FPS), 1)
    # zoompan 的縮放量會量化到整數來源像素，直接對 1080p 做會讓文字每隔幾格抖一下。
    # 先放大 2 倍再 zoompan 回 1080p，縮放步階落在實際像素上，字就不會閃爍。
    zoompan = (
        f"scale={W*2}:{H*2},"
        f"zoompan=z='min(1+({ZOOM_END}-1)*on/{frames},{ZOOM_END})'"
        f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={W}x{H}:fps={VIDEO_FPS}"
    )
    fade_out_start = max(duration - CLIP_FADE, 0)
    vf = f"{zoompan},fade=in:st=0:d={CLIP_FADE},fade=out:st={fade_out_start:.2f}:d={CLIP_FADE}"
    af = f"afade=in:st=0:d={CLIP_FADE},afade=out:st={fade_out_start:.2f}:d={CLIP_FADE}"

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(image_path),
        "-i", str(audio_path),
        "-t", f"{duration:.2f}",
        "-vf", vf,
        "-af", af,
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(VIDEO_FPS),
        # 取樣率/聲道固定下來，後面 concat 才能安全地直接 stream copy
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-shortest",
        str(out_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg 片段合成失敗：{result.stderr[-800:]}")

def concat_clips(clip_paths, out_path):
    """串接所有片段（編碼參數一致，可直接 stream copy，不需重新轉檔）"""
    list_file = Path(out_path).parent / "concat_list.txt"
    with open(list_file, "w", encoding="utf-8") as f:
        for p in clip_paths:
            f.write(f"file '{Path(p).resolve().as_posix()}'\n")

    cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg 片段串接失敗：{result.stderr[-800:]}")
    size_mb = Path(out_path).stat().st_size / 1024 / 1024
    print(f"✅ 影片生成完成：{out_path}（{size_mb:.1f} MB）")

# ── Facebook 影片上傳 ─────────────────────────────────────────────────────────
# ── Shorts：把每集開場做成直式短片 ──────────────────────────────────────
# 長片主要觸及已訂閱的人；Shorts 是 YouTube 主動推給新觀眾的格式。
# 每集的 Hook 本來就是設計來抓注意力的一分鐘，直接拿來用。
# 週五短片（YouTube Shorts＋Facebook Reels）：2026-12-15 使用者取消，SHORTS_ENABLED=true 可恢復
SHORTS_ENABLED = os.environ.get("SHORTS_ENABLED", "false").lower() == "true"


class _SkipShort(Exception):
    pass


SHORT_W, SHORT_H = 1080, 1920
SHORT_MAX_SEC    = 58.5      # Shorts 建議 60 秒內，留一點餘裕
SHORT_VIDEO_Y    = 640       # 16:9 畫面在直式畫布中的位置
SHORT_SUB_Y      = 1300      # 字幕區塊頂端


def _short_cut_time(cues, hook_duration):
    """在最後一句完整台詞結束時切，不讓短片停在半句話"""
    limit = min(hook_duration, SHORT_MAX_SEC)
    ends = [b for a, b, _ in cues if b <= limit + 0.05]
    return max(ends) + 0.3 if ends else limit


_NO_LINE_START = "，。、；：？！）」』…—"


def _wrap_cjk(draw, text, font, max_width):
    """中文斷行：標點不放在行首，改掛在上一行行尾（避頭點）"""
    lines = wrap_text(draw, text, font, max_width)
    for i in range(1, len(lines)):
        while lines[i] and lines[i][0] in _NO_LINE_START:
            lines[i - 1] += lines[i][0]
            lines[i] = lines[i][1:]
    return [l for l in lines if l]


def _short_canvas(bold_path, reg_path):
    """所有短片共用的直式底圖：頂端色條與底部導流到完整版"""
    bg = Image.new("RGB", (SHORT_W, SHORT_H), SC["bg"])
    d = ImageDraw.Draw(bg)
    d.rectangle([0, 0, SHORT_W, 10], fill=SC["bar"])
    d.line([60, 1700, SHORT_W - 60, 1700], fill=SC["dot_off"], width=2)
    d.text((60, 1730), "完整版請到 YouTube 搜尋「第一性原理拆解智慧製造」",
           font=ImageFont.truetype(reg_path, 36), fill=SC["muted"])
    d.text((60, 1800), "欣晨工業 Hsin-Chan Industrial",
           font=ImageFont.truetype(bold_path, 38), fill=SC["accent"])
    return bg, d


def _short_subtitles(cues, bold_path, tmp, prefix):
    """每句字幕一張透明圖，深色底塊確保在任何畫面上都讀得到

    Shorts 多半在靜音狀態下滑過，沒有字幕等於沒有內容。用 Pillow 畫成圖
    再疊上去，與長片同一套字型，也不依賴 ffmpeg 的 libass 設定。
    """
    f_sub = ImageFont.truetype(bold_path, 54)
    out = []
    for i, (a, b, txt) in enumerate(cues):
        im = Image.new("RGBA", (SHORT_W, 360), (0, 0, 0, 0))
        sd = ImageDraw.Draw(im)
        lines = _wrap_cjk(sd, txt, f_sub, SHORT_W - 160)[:4]
        box_h = 76 * len(lines) + 40
        sd.rounded_rectangle([50, 0, SHORT_W - 50, box_h], radius=18, fill=(0, 0, 0, 170))
        for j, line in enumerate(lines):
            w = sd.textbbox((0, 0), line, font=f_sub)[2]
            sd.text(((SHORT_W - w) / 2, 20 + j * 76), line, font=f_sub, fill=WHITE)
        p = tmp / f"{prefix}_sub_{i:02d}.png"
        im.save(p)
        out.append((a, b, p))
    return out


def _render_vertical(frame_path, audio_src, duration, subs, out_path, video_src=None,
                     fade_in=True, fade_out=True):
    """直式底圖＋（選用）16:9 影片＋字幕疊圖 → 一段 1080×1920 片段

    編碼參數與長片片段一致（30fps、yuv420p、AAC 44.1k 雙聲道），
    多段短片可以直接 stream copy 串接。
    """
    inputs = ["-loop", "1", "-t", f"{duration:.2f}", "-i", str(frame_path)]
    if video_src:
        inputs += ["-i", str(video_src)]
        audio_idx, first_sub = 1, 2
        chain = [f"[1:v]scale={SHORT_W}:608,setsar=1[v]",
                 f"[0:v][v]overlay=0:{SHORT_VIDEO_Y}[s0]"]
    else:
        inputs += ["-i", str(audio_src)]
        audio_idx, first_sub = 1, 2
        chain = ["[0:v]null[s0]"]
    for _, _, p in subs:
        inputs += ["-loop", "1", "-t", f"{duration:.2f}", "-i", str(p)]
    for i, (a, b, _) in enumerate(subs):
        chain.append(f"[s{i}][{i + first_sub}:v]overlay=0:{SHORT_SUB_Y}"
                     f":enable='between(t,{a:.2f},{b:.2f})'[s{i + 1}]")
    # 段與段之間不淡出淡入：每段都暗一下，四十秒的短片會閃黑四次，
    # 正好給觀眾滑走的時機。只在整支片的開頭與結尾淡入淡出。
    fade = max(duration - 0.4, 0)
    vf = [f for f in (f"fade=in:st=0:d=0.25" if fade_in else "",
                      f"fade=out:st={fade:.2f}:d=0.4" if fade_out else "") if f]
    chain.append(f"[s{len(subs)}]{','.join(vf) or 'null'}[vout]")
    af = f",afade=out:st={fade:.2f}:d=0.4" if fade_out else ""
    chain.append(f"[{audio_idx}:a]atrim=0:{duration:.2f},apad=whole_dur={duration:.2f}{af}[aout]")
    cmd = ["ffmpeg", "-y", *inputs,
           "-filter_complex", ";".join(chain),
           "-map", "[vout]", "-map", "[aout]", "-t", f"{duration:.2f}",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(VIDEO_FPS),
           # Facebook Reels 規格要求 48 kHz；YouTube Shorts 兩者皆可
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"Shorts 合成失敗：{r.stderr[-600:]}")


def make_short(hook_clip, cues, ep_title, out_path, bold_path, reg_path, tmp):
    """備援版：直接拿開場 Hook 做直式短片（腳本沒有 short 段落時使用）"""
    hook_duration = get_audio_duration(hook_clip)
    T = _short_cut_time(cues, hook_duration)
    cues = [(a, min(b, T), t) for a, b, t in cues if a < T]

    bg, d = _short_canvas(bold_path, reg_path)
    f_eyebrow = ImageFont.truetype(bold_path, 40)
    f_title = ImageFont.truetype(DISPLAY_FONT or bold_path, 66)
    lines = _wrap_cjk(d, ep_title, f_title, SHORT_W - 120)[:4]
    # 節目名＋片名整組在上方區域（約 60–600）垂直置中，避免下方留一大塊空白
    y = 60 + (540 - (80 + 90 * len(lines))) // 2
    d.text((60, y), "第一性原理拆解智慧製造", font=f_eyebrow, fill=SC["accent"])
    y += 80
    for line in lines:
        d.text((60, y), line, font=f_title, fill=SC["text"])
        y += 90
    frame = tmp / "short_bg.png"
    bg.save(frame)

    subs = _short_subtitles(cues, bold_path, tmp, "short")
    _render_vertical(frame, hook_clip, T, subs, out_path, video_src=hook_clip)
    print(f"📱 Shorts 完成（開場版）：{T:.1f} 秒、{len(subs)} 句字幕")
    return T


SHORT_LABELS = {"problem": "問題", "benefit": "效益"}


def make_short_from_script(sh, out_path, bold_path, reg_path, tmp):
    """主要版本：問題 → 效益 → 三個執行步驟，每段一張大字卡

    順序刻意把效益放在步驟之前：先讓觀眾知道為什麼值得看完，再講怎麼做。
    每段畫面上的大字是重點本身，旁白負責展開，底部燒進旁白字幕。
    """
    steps = sh["steps"]
    clips, total = [], 0.0
    for n, part in enumerate(SHORT_PARTS):
        dialogue = [t for t in sh["dialogue"] if t.get("part") == part]
        if not dialogue:
            continue
        audio, cues = synthesize_dialogue(dialogue, tmp, f"short_{part}")
        duration = get_audio_duration(audio) + 0.25

        if part in SHORT_LABELS:
            label, text, color = SHORT_LABELS[part], sh[part], SC["accent"]
        else:
            i = int(part[-1]) - 1
            tag = str(steps[i].get("tag", ""))
            label, text, color = f"STEP {i + 1}｜{tag}", str(steps[i].get("text", "")), SC["text"]

        bg, d = _short_canvas(bold_path, reg_path)
        d.text((60, 150), "第一性原理拆解智慧製造",
               font=ImageFont.truetype(bold_path, 38), fill=SC["muted"])
        # 進度點：觀眾知道還剩幾段，比較願意看完
        for k in range(len(SHORT_PARTS)):
            cx = 60 + k * 44
            d.ellipse([cx, 225, cx + 22, 247], fill=SC["bar"] if k <= n else SC["dot_off"])
        f_main = ImageFont.truetype(DISPLAY_FONT or bold_path, 84)
        main_lines = _wrap_cjk(d, text, f_main, SHORT_W - 120)[:6]
        # 標籤＋重點整組在 300–1260 之間垂直置中：重點只有一兩行時，
        # 不會在字幕上方留下一大片空白
        y = 300 + (960 - (124 + 116 * len(main_lines))) // 2
        d.text((60, y), label, font=ImageFont.truetype(bold_path, 64),
               fill=color if part in SHORT_LABELS else SC["accent"])
        y += 124
        for line in main_lines:
            d.text((60, y), line, font=f_main, fill=SC["text"])
            y += 116
        frame = tmp / f"short_{part}.png"
        bg.save(frame)

        subs = _short_subtitles(cues, bold_path, tmp, f"short_{part}")
        clip = tmp / f"short_{part}.mp4"
        _render_vertical(frame, audio, duration, subs, clip,
                         fade_in=(n == 0), fade_out=(part == SHORT_PARTS[-1]))
        clips.append(clip)
        total += duration

    concat_clips(clips, out_path)
    print(f"📱 Shorts 完成（問題→效益→步驟）：{total:.1f} 秒、{len(clips)} 段")
    return total


def _youtube_client():
    client_id     = os.environ.get("YT_CLIENT_ID")
    client_secret = os.environ.get("YT_CLIENT_SECRET")
    refresh_token = os.environ.get("YT_REFRESH_TOKEN")
    if not all([client_id, client_secret, refresh_token]):
        return None
    creds = Credentials(
        token=None, refresh_token=refresh_token,
        client_id=client_id, client_secret=client_secret,
        token_uri="https://oauth2.googleapis.com/token", scopes=YT_SCOPES,
    )
    creds.refresh(GoogleRequest())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_short_to_youtube(short_path, ep_title, full_video_id, publish_at=None):
    """上傳 Shorts 並導流到完整版

    直式且三分鐘內的影片 YouTube 會自動歸為 Shorts；標題與說明加上
    #Shorts 讓分類更確定。說明欄放完整版連結，看完短片的人才有路可走。
    """
    youtube = _youtube_client()
    if not youtube:
        return None
    title = f"{ep_title} #Shorts"
    if len(title) > 100:
        title = ep_title[:90] + "… #Shorts"
    desc = (f"完整版 👉 https://youtu.be/{full_video_id}\n\n"
            f"《第一性原理拆解智慧製造》每 10 天更新一集。\n"
            f"🌐 {SITE_URL}\n\n#Shorts #智慧製造 #第一性原理 #欣晨工業")
    status = {"privacyStatus": "unlisted" if UPLOAD_TEST else "public",
              "selfDeclaredMadeForKids": False}
    if publish_at and not UPLOAD_TEST:
        status.update(privacyStatus="private",
                      publishAt=publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    req = youtube.videos().insert(
        part="snippet,status",
        body={"snippet": {"title": title, "description": desc, "categoryId": "28",
                          "defaultLanguage": "zh-TW",
                          "tags": ["Shorts", "智慧製造", "第一性原理", "欣晨工業"]},
              "status": status},
        media_body=MediaFileUpload(str(short_path), mimetype="video/mp4", resumable=True),
    )
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    sid = resp.get("id")
    when = f"已排程 {publish_at:%m/%d %H:%M} 發布" if publish_at and not UPLOAD_TEST else "上傳完成"
    print(f"✅ Shorts {when}：https://youtube.com/shorts/{sid}")
    return sid


SHOW_PLAYLIST = "第一性原理拆解智慧製造"


def _wait_playlist(youtube, pl_id, tries=8):
    """剛建立的播放清單要過幾秒才查得到，馬上加影片會回 404 playlistNotFound"""
    for k in range(tries):
        try:
            youtube.playlistItems().list(part="id", playlistId=pl_id, maxResults=1).execute()
            return
        except Exception:                               # noqa: BLE001
            time.sleep(3 * (k + 1))


def add_to_show_playlist(video_id, youtube=None):
    """把這一集加進節目播放清單，找不到清單就建一個

    播放清單在 YouTube 搜尋結果裡是獨立的一列，也會在看完一集時自動接下一集，
    觀看時間拉長，演算法才會繼續推薦。私人／排程中的影片也能先加入，公開後才顯示。
    """
    youtube = youtube or _youtube_client()
    if not youtube or not video_id:
        return None
    pl_id, token = None, None
    while not pl_id:
        resp = youtube.playlists().list(part="snippet", mine=True, maxResults=50,
                                        pageToken=token).execute()
        pl_id = next((p["id"] for p in resp.get("items", [])
                      if p["snippet"]["title"] == SHOW_PLAYLIST), None)
        token = resp.get("nextPageToken")
        if not token:
            break
    if not pl_id:
        pl_id = youtube.playlists().insert(part="snippet,status", body={
            "snippet": {"title": SHOW_PLAYLIST, "defaultLanguage": "zh-TW",
                        "description": ("用第一性原理與馬斯克五步演算法（質疑、刪除、簡化、加速、自動化）"
                                        "拆解智慧製造。每 10 天更新一集，附繁中／英文字幕。\n"
                                        f"每集重點與執行 SOP：{SITE_URL}/videos.html\n"
                                        "製作：欣晨工業有限公司 Hsin-Chan Industrial")},
            "status": {"privacyStatus": "public"},
        }).execute()["id"]
        print(f"   🆕 建立播放清單「{SHOW_PLAYLIST}」")
        _wait_playlist(youtube, pl_id)
    existing = youtube.playlistItems().list(part="contentDetails", playlistId=pl_id,
                                            videoId=video_id).execute()
    if not existing.get("items"):
        youtube.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": pl_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
    print(f"✅ 已加入播放清單：https://www.youtube.com/playlist?list={pl_id}")
    return pl_id


def upload_reel_to_facebook(short_path, sh, ep_title, full_video_id, publish_at=None):
    """同一支直式短片也發到 Facebook Reels

    粉專的一般影片只推給既有粉絲，Reels 會推給沒追蹤的人，是粉專觸及新客的主要管道。
    三段式上傳：start 取得 video_id → rupload 傳檔 → finish 發布或排程。
    """
    page_id = os.environ["FB_PAGE_ID"]
    token   = os.environ["FB_ACCESS_TOKEN"]
    graph   = f"https://graph.facebook.com/v25.0/{page_id}/video_reels"

    def _ok(resp, step):
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"Reels {step} 失敗：{data['error'].get('message')}")
        return data

    vid = _ok(requests.post(graph, data={"upload_phase": "start", "access_token": token},
                            timeout=60), "start")["video_id"]
    size = Path(short_path).stat().st_size
    with open(short_path, "rb") as f:
        _ok(requests.post(f"https://rupload.facebook.com/video-upload/v25.0/{vid}",
                          headers={"Authorization": f"OAuth {token}", "offset": "0",
                                   "file_size": str(size),
                                   "Content-Type": "application/octet-stream"},
                          data=f, timeout=300), "upload")

    # 短片是開場 Hook 備援版時沒有 short 段落，只放片名
    if sh:
        steps = "\n".join(f"{i}. {s.get('text', '')}" for i, s in enumerate(sh.get("steps", []), 1))
        head = f"{sh.get('problem', '')}\n\n✅ {sh.get('benefit', '')}\n\n{steps}"
    else:
        head = ep_title
    desc = (f"{head}\n\n"
            f"▶️ 完整版：https://youtu.be/{full_video_id}\n"
            f"🌐 {SITE_URL}\n"
            "#智慧製造 #第一性原理 #製造業 #工廠管理 #欣晨工業")
    form = {"upload_phase": "finish", "video_id": vid, "access_token": token,
            "description": desc,
            # 腳本與配音由 AI 產生，照實揭露
            "is_ai_generated": "true"}
    if UPLOAD_TEST:
        # 上傳測試只存成草稿：整條上傳流程都真的走過，但不會出現在粉專上
        form["video_state"] = "DRAFT"
    elif publish_at:
        form.update(video_state="SCHEDULED",
                    scheduled_publish_time=str(int(publish_at.timestamp())))
    else:
        form["video_state"] = "PUBLISHED"
    _ok(requests.post(graph, data=form, timeout=60), "finish")
    when = ("已存成草稿（上傳測試，請到 Meta Business Suite 刪除）" if UPLOAD_TEST
            else f"已排程 {publish_at:%m/%d %H:%M} 發布" if publish_at else "已發布")
    print(f"✅ Facebook Reels {when}：video {vid}")
    return vid


def upload_video_to_facebook(video_path, caption, publish_at=None):
    if UPLOAD_TEST:
        print("📤 上傳測試模式：跳過 Facebook（FB 沒有不公開上傳可用）")
        return None
    page_id = os.environ["FB_PAGE_ID"]
    token   = os.environ["FB_ACCESS_TOKEN"]

    # 貼文本身要帶上官網與 YouTube。三個據點互相指向，搜尋引擎與
    # LLM 才會把它們歸成同一個實體，而不是三個不相干的東西。
    caption = caption + (
        f"\n\n─────────────────────────────\n"
        f"欣晨工業有限公司｜Hsin-Chan Industrial Co., Ltd.\n"
        f"🌐 官網 https://www.hsinchan.com\n"
        f"▶️ YouTube {YT_CHANNEL_URL}\n"
        f"📞 +886-3-381-4497\n"
        f"📍 台灣桃園市大園區中正東路三段490號"
    )

    form = {"description": caption, "access_token": token}
    if publish_at:
        # 兩個欄位必須同時送。只送 scheduled_publish_time 而 published 維持
        # 預設 true，Facebook 會直接發布並默默忽略排程時間。
        form["published"] = "false"
        form["scheduled_publish_time"] = str(int(publish_at.timestamp()))

    print("📤 上傳影片到 Facebook...")
    with open(video_path, "rb") as vf:
        resp = requests.post(
            f"https://graph-video.facebook.com/v25.0/{page_id}/videos",
            data=form,
            files={"source": ("video.mp4", vf, "video/mp4")},
            timeout=180,
        )
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Facebook API 錯誤：{data['error']['message']}")
    when = f"已排程 {publish_at:%m/%d %H:%M} 發布" if publish_at else "發布成功"
    print(f"✅ Facebook 影片{when}！Video ID：{data.get('id')}")
    return data.get("id")

# ── YouTube 影片上傳 ───────────────────────────────────────────────────────────
def upload_video_to_youtube(video_path, slide_title, caption, topic_tag, date_str, publish_at=None):
    client_id     = os.environ.get("YT_CLIENT_ID")
    client_secret = os.environ.get("YT_CLIENT_SECRET")
    refresh_token = os.environ.get("YT_REFRESH_TOKEN")

    if not all([client_id, client_secret, refresh_token]):
        print("⚠️  缺少 YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN，跳過 YouTube 上傳")
        return None

    print("📺 上傳影片到 YouTube...")

    # 用 refresh token 取得 access token
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        client_id=client_id,
        client_secret=client_secret,
        token_uri="https://oauth2.googleapis.com/token",
        scopes=YT_SCOPES,
    )
    creds.refresh(GoogleRequest())

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    # 標題前置：搜尋結果約 60 字就截斷，開頭字元最珍貴。
    # 原本的「【智慧製造】」前綴與英文品牌後綴會把效益擠出顯示範圍。
    yt_title = f"{slide_title}｜欣晨工業"
    if len(yt_title) > 100:
        yt_title = yt_title[:97] + "..."

    yt_desc = (
        f"{caption}\n\n"
        f"─────────────────────────────\n"
        f"欣晨工業有限公司｜Hsin-Chan Industrial Co., Ltd.\n"
        f"🌐 官網 https://www.hsinchan.com\n"
        f"📘 Facebook {FB_PAGE_URL}\n"
        f"📞 +886-3-381-4497\n"
        f"📍 台灣桃園市大園區中正東路三段490號\n"
        f"⏰ 週一至週五 08:00–17:30\n\n"
        f"欣晨工業1996年創立，以豐田生產方式（TPS）為核心，提供精密自動化設備與工業耗材。\n"
        f"服務：機械手臂整合、AOI視覺檢測、數位雙生、工業加熱器、熱電偶、一體式料管。"
    )

    tags = [
        "智慧製造", "工業自動化", "欣晨工業", "Hsin-Chan Industrial",
        "台灣製造", "豐田生產方式", "TPS", "精密製造", "桃園工業",
        topic_tag, "Industry 4.0", "工業4.0", "製造業",
    ]

    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {
                "title":       yt_title,
                "description": yt_desc,
                "tags":        tags,
                "categoryId":  "28",   # Science & Technology
                "defaultLanguage": "zh-TW",
            },
            "status": {
                # 測試用 unlisted（中文介面「不公開」）而非 private（「私人」）：
                # private 只有頻道擁有者登入後看得到，審片的人拿到連結也打不開；
                # unlisted 憑連結就能看，但不進搜尋、不出現在頻道頁。
                "privacyStatus":           "unlisted" if UPLOAD_TEST else "public",
                "selfDeclaredMadeForKids": False,
                # 排程發布：YouTube 規定此時須為 private，到 publishAt 自動轉公開
                **({"privacyStatus": "private",
                    "publishAt": publish_at.astimezone(timezone.utc)
                                           .strftime("%Y-%m-%dT%H:%M:%SZ")}
                   if publish_at and not UPLOAD_TEST else {}),
            },
        },
        media_body=media,
    )

    # resumable upload loop
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            print(f"   上傳中... {pct}%", end="\r")

    video_id = response.get("id")
    when = (f"已排程 {publish_at:%m/%d %H:%M} 發布" if publish_at and not UPLOAD_TEST
            else "發布成功")
    print(f"\n✅ YouTube 影片{when}！https://youtu.be/{video_id}")
    return video_id

def preflight_check():
    """開跑前先驗證金鑰

    配音是流程最後才用到 OpenAI，但金鑰無效時整支影片已經跑了好幾分鐘、
    腳本的模型費用也付掉了。這裡用一次免費的 models.list() 先確認，
    讓失敗在幾秒內發生而不是七分鐘後。
    """
    print("🔑 檢查金鑰…")
    missing = [k for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"缺少必要的環境變數：{', '.join(missing)}")

    key = os.environ["OPENAI_API_KEY"]
    if key != key.strip():
        # GitHub Secret 會原樣保存貼上的內容，多一個換行就會 401
        print("   ⚠️  OPENAI_API_KEY 前後有空白字元，已自動去除")
        os.environ["OPENAI_API_KEY"] = key.strip()

    # 只印長度與前綴，不印任何金鑰內容：長度足以看出是否貼到截斷的 key，
    # 而 GitHub 的遮罩對完整字串才有效，印出片段反而會造成外洩。
    k = os.environ["OPENAI_API_KEY"]
    prefix = "sk-proj-" if k.startswith("sk-proj-") else ("sk-" if k.startswith("sk-") else "（非 sk- 開頭）")
    print(f"   OPENAI_API_KEY：長度 {len(k)}、前綴 {prefix}")

    from openai import OpenAI
    try:
        OpenAI(api_key=os.environ["OPENAI_API_KEY"]).models.list()
    except Exception as e:                      # noqa: BLE001
        raise RuntimeError(
            f"OPENAI_API_KEY 無法通過驗證：{e}\n"
            "請到 https://platform.openai.com/api-keys 重新產生，"
            "並更新 repo 的 OPENAI_API_KEY secret（注意結尾不要帶換行或空白）"
        ) from None
    print("   ✅ 金鑰可用")

    # 探測配音來源：依 azure → edge → openai 的順序，第一個通過的就用到底，
    # 而不是跑到一半才發現、或讓同一支影片混用兩種聲線。
    # 探測句要和真實台詞長度相當（先前用「測試」兩字，短句過、長句敗，
    # 2026-11-10 因此整支報銷）。edge-tts 目前約 1/4 成功率，單次通過
    # 說明不了什麼，要連續三句都通過才採用。
    PROBES = ["第一性原理的作法是，先問這條規格是誰訂的、為什麼，再決定要不要刪掉它。",
              "很多工廠花了三年做智慧製造，問他們哪裡變聰明了，卻答不出來。",
              "先找出一個每天都在做的決策，再決定要量哪一個點。"]
    LABEL = {"openai": f"OpenAI {TTS_MODEL}（{VOICES['openai']['A']}／{VOICES['openai']['B']}，台灣口音、自然對談）",
             "azure": "Azure 語音服務（備援，台灣中文原生語音）",
             "edge": "edge-tts（備援，台灣中文原生語音，非官方端點）"}
    order = ["openai", "azure", "edge"]
    order = order[order.index(ACTIVE_TTS["provider"]):] if ACTIVE_TTS["provider"] in order else order
    if not (AZURE_SPEECH_KEY and AZURE_SPEECH_REGION) and "azure" in order:
        order.remove("azure")
        print("   （未設定 AZURE_SPEECH_KEY，略過 Azure 語音服務）")

    probe = Path(tempfile.gettempdir()) / "_tts_probe.mp3"
    chosen = None
    for name in order:
        fn = {"openai": _tts_openai, "azure": _tts_azure, "edge": _tts_edge}[name]
        try:
            for sentence in (PROBES if name == "edge" else PROBES[:1]):
                probe.unlink(missing_ok=True)
                fn(sentence, VOICES[name]["A"], probe)
                if not (probe.exists() and probe.stat().st_size > 0):
                    raise RuntimeError("回傳空音檔")
            chosen = name
            break
        except Exception as e:                  # noqa: BLE001
            print(f"   ⚠️  {name} 無法使用（{str(e)[:80]}），改試下一個來源")
        finally:
            probe.unlink(missing_ok=True)

    if not chosen:
        raise RuntimeError("沒有可用的配音來源（OpenAI、Azure、edge-tts 都失敗）")
    ACTIVE_TTS["provider"] = chosen
    HOST_VOICES.update(VOICES[chosen])
    if chosen != TTS_PROVIDER:
        alert(f"配音改用備援（{LABEL[chosen]}）：主要配音 {LABEL.get(TTS_PROVIDER, TTS_PROVIDER)} 無法使用，"
              "聲線與平常不同。請檢查 OPENAI_API_KEY 與 OpenAI 帳戶額度。")
    print(f"🎙️  配音來源：{LABEL[chosen]}\n")

def _hms(seconds):
    """YouTube 章節格式：未滿一小時用 M:SS，超過才用 H:MM:SS"""
    total = int(seconds)
    h, m, sec = total // 3600, (total % 3600) // 60, total % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# 欣晨的產品與服務：名稱、台詞裡可能的說法、官網頁面
SOLUTION_PAGES = [
    ("數位雙生自動化設計規劃", ("數位雙生", "數位孿生"), "service-digital-twin.html"),
    ("機械手臂應用整合", ("機械手臂",), "service-robot-integration.html"),
    ("單機自動化設計製造", ("單機自動化", "自動化設備設計"), "service-custom-automation.html"),
    ("視覺檢測 AOI", ("視覺檢測", "AOI"), "service-machine-vision.html"),
    ("夾治具設計製造", ("夾治具", "治具"), "service-fixture-design.html"),
    ("設備智能化（PLC／HMI／IoT、預知保養）", ("設備智能化", "預知保養", "遠端監控"), "service-smart-upgrade.html"),
    ("高濃度奈米氣泡流體產業應用", ("奈米氣泡",), "service-nano-bubble.html"),
    ("工業加熱器", ("加熱器", "加熱圈"), "product-heater.html"),
    ("熱電偶", ("熱電偶",), "product-thermocouple.html"),
    ("一體式料管", ("料管",), "product-integrated-barrel.html"),
    ("碳化矽保護管", ("碳化矽", "保護管"), "product-sic-tube.html"),
    ("耐火材料", ("耐火",), "product-refractory.html"),
]


def build_description(script, chapters):
    """組出說明欄：重點、SOP、效益、章節

    這段要能脫離影片獨立閱讀——說明欄會被搜尋索引，是引流的主要入口，
    而且沒看完影片的人也該帶得走東西。
    章節時間軸由實際段落長度算出，不是請模型猜的。
    """
    NL = "\n"
    parts = []
    # 說明欄第一行就是本集要解決的問題：YouTube 搜尋讀得到，觀眾在標題之外也一眼看懂
    # 結論先說：問題、解法、預估金額、系統影響放在說明欄最前面
    head = []
    for key, label in (("problem_statement", "🎯 本集解決"), ("conclusion", "✅ 結論"),
                       ("savings_estimate", "💰 預估可省"), ("system_impact", "🔗 對系統的影響")):
        if script.get(key):
            head.append(f"{label}：{script[key]}")
    if head:
        parts.append(NL.join(head))

    # 欣晨解決方案：第三幕解法段落提到的產品與服務，連到官網對應頁
    sol_text = " ".join(str(t.get("line", "")) + " " + " ".join(map(str, b.get("bullets", [])))
                        for dim in script.get("dimensions", []) for b in dim.get("beats", [])[2:3]
                        for t in b.get("dialogue", []))
    links = [f"・{name}　{SITE_URL}/{page}" for name, keys, page in SOLUTION_PAGES
             if any(k in sol_text for k in keys)]
    if links:
        parts.append("【🔧 欣晨解決方案】" + NL + NL.join(links))
    parts.append(script["fb_caption"].split("#")[0].strip())

    if script.get("key_points"):
        parts.append("【本集重點】" + NL + NL.join(
            f"{i}. {pt}" for i, pt in enumerate(script["key_points"], 1)))

    if script.get("sop_steps"):
        parts.append("【導入 SOP：明天就能開始】" + NL + NL.join(
            f"Step {i}　{st}" for i, st in enumerate(script["sop_steps"], 1)))

    if script.get("benefits"):
        parts.append("【執行效益】" + NL + NL.join(f"・{b}" for b in script["benefits"]))

    if script.get("sources"):
        parts.append("【📚 資料來源】" + NL + NL.join(
            f"[{x['id']}] {x.get('title', '')}（{'，'.join(v for v in (x.get('publisher'), x.get('date')) if v)}）{NL}{x['url']}"
            for x in script["sources"]) + NL + "（標示「欣晨估算」的數字為節目依公開資料推算的量級，非保證值）")

    if chapters:
        # YouTube 章節規則：第一章必須是 0:00，且至少三章
        parts.append("【章節】" + NL + NL.join(
            f"{_hms(t)} {label}" for label, t in chapters))

    tags = "#" + script["fb_caption"].split("#", 1)[1] if "#" in script["fb_caption"] else ""
    if tags:
        parts.append(tags.strip())
    return (NL + NL).join(parts)


def _srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def build_srt(cues, texts=None):
    """由時間軸組出 SRT；texts 可換成其他語言，順序必須與 cues 一致"""
    lines = []
    for i, (start, end, zh) in enumerate(cues, 1):
        text = (texts[i - 1] if texts and i - 1 < len(texts) else zh).strip()
        if not text:
            continue
        lines.append(f"{i}")
        lines.append(f"{_srt_time(start)} --> {_srt_time(end)}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines)


def translate_lines(lines, targets=("en", "ja")):
    """把台詞整批翻譯成其他語言

    逐句翻譯會失去上下文、也貴；整批送並要求回傳等長陣列，
    數量對不上就放棄該語言，不讓字幕錯位。
    """
    import anthropic as _a
    client = _a.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    names = {"en": "English", "ja": "Japanese"}
    out = {}
    for lang in targets:
        payload = json.dumps(lines, ensure_ascii=False)
        prompt = (
            "以下是一支繁體中文智慧製造教學影片的逐句字幕，JSON 陣列格式。\n"
            f"請翻成{names[lang]}，用於影片字幕：口語、簡潔、一句對一句。\n"
            "專有名詞（IIoT、OEE、SMED、AOI、PLC 等）保留原文。\n"
            "只輸出一個等長的 JSON 字串陣列，不要任何說明文字。\n\n"
            + payload
        )
        try:
            msg = client.messages.create(
                model=TRANSLATE_MODEL, max_tokens=16000,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
            start, end = raw.find("["), raw.rfind("]")
            got = json.loads(raw[start:end + 1])
            if len(got) != len(lines):
                raise ValueError(f"翻譯句數不符（{len(got)} vs {len(lines)}），會造成字幕錯位")
            out[lang] = got
            print(f"   ✅ {names[lang]} 字幕（{len(got)} 句）")
        except Exception as e:                      # noqa: BLE001
            print(f"   ⚠️  {names[lang]} 字幕翻譯失敗，略過：{e}")
    return out


def upload_captions(video_id, srt_files):
    """把字幕軌上傳到 YouTube

    captions.insert 需要 youtube.force-ssl 權限，比上傳影片的
    youtube.upload 更大。若現有 refresh token 權限不足，就只記錄警告，
    不讓字幕問題害掉已經成功上傳的影片。
    """
    if not video_id or not srt_files:
        return
    client_id     = os.environ.get("YT_CLIENT_ID")
    client_secret = os.environ.get("YT_CLIENT_SECRET")
    refresh_token = os.environ.get("YT_REFRESH_TOKEN")
    if not all([client_id, client_secret, refresh_token]):
        return

    print("💬 上傳字幕軌...")
    try:
        creds = Credentials(
            token=None, refresh_token=refresh_token,
            client_id=client_id, client_secret=client_secret,
            token_uri="https://oauth2.googleapis.com/token",
            scopes=YT_SCOPES,
        )
        creds.refresh(GoogleRequest())
        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    except Exception as e:                          # noqa: BLE001
        print(f"   ⚠️  字幕授權失敗，略過：{e}")
        return

    names = {"zh-TW": "繁體中文", "en": "English", "ja": "日本語"}
    for lang, body in srt_files.items():
        tmp_srt = Path(tempfile.gettempdir()) / f"cap_{lang}.srt"
        tmp_srt.write_text(body, encoding="utf-8")
        try:
            youtube.captions().insert(
                part="snippet",
                body={"snippet": {"videoId": video_id, "language": lang,
                                  "name": names.get(lang, lang), "isDraft": False}},
                media_body=MediaFileUpload(str(tmp_srt), mimetype="application/octet-stream"),
            ).execute()
            print(f"   ✅ {names.get(lang, lang)}")
        except Exception as e:                      # noqa: BLE001
            msg = str(e)
            if "insufficient" in msg.lower() or "forbidden" in msg.lower() or "403" in msg:
                print(f"   ⚠️  {lang} 失敗：YT_REFRESH_TOKEN 權限不足。"
                      "請用 scripts/get_youtube_token.py 重新授權（已含 force-ssl）")
            else:
                print(f"   ⚠️  {lang} 失敗：{msg[:160]}")
        finally:
            tmp_srt.unlink(missing_ok=True)


# ── 主程式 ───────────────────────────────────────────────────────────────────
def main():
    print("═══════════════════════════════════════════")
    print(f"  {SERIES_NAME_ZH} — 雙主持人長片自動發布")
    print("═══════════════════════════════════════════")

    dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"
    if dry_run:
        print("⚠️  DRY RUN：只產生影片，不上傳\n")

    preflight_check()

    topic_title, topic_tag, topic_angle, date_str = get_today_topic()

    # 1. 生成腳本
    #    FIXTURE_SCRIPT 指向一份現成的腳本 JSON，用來跳過這一步。
    #    腳本生成是唯一需要 Anthropic 的環節，跳過它就能在額度受限時
    #    仍然真實驗證其餘全部流程：生圖、圖解、字型、配音、算圖、
    #    字幕、以及真正的 FB / YouTube 上傳。
    fixture = os.environ.get("FIXTURE_SCRIPT")
    if fixture:
        script = json.loads(Path(fixture).read_text(encoding="utf-8"))
        validate_script(script, check_length=False, check_content=False)
        print(f"📄 使用現成腳本：{fixture}（跳過 Claude，不耗用 Anthropic 額度）")
    else:
        script = generate_video_script(topic_title, topic_angle)
        if REVIEW_ENABLED:
            script = review_script(script, topic_title, topic_angle)
    print(f"\n📝 影片主標：{script['video_title']}")
    global SPEECH_RATE_PCT
    est = estimate_script_seconds(script)
    SPEECH_RATE_PCT = 0 if fixture else speedup_for(est)
    if SPEECH_RATE_PCT:
        print(f"⏩ 粗估 {est/60:.1f} 分鐘，配音語速加快 {SPEECH_RATE_PCT}% 收進 15 分鐘內")
    for dim in script["dimensions"]:
        print(f"   維度：{dim['name']}")

    # 2. 載入字型
    bold_path, reg_path = load_fonts()
    global DISPLAY_FONT
    DISPLAY_FONT = load_display_font(bold_path)
    print(f"\n🔤 字型：標題 {Path(DISPLAY_FONT).name} ／ 內文 {Path(reg_path).name}")

    # 章節編號只算「有章節卡」的 beats：核心觀念 + 三維度 + 反思，不含 hook/outro
    total_chapters = len(script["concept_beats"]) \
        + sum(len(dim["beats"]) for dim in script["dimensions"]) \
        + len(script["reflection_beats"])
    chapter_idx = 0

    # 圖解覆蓋率：教學內容靠圖解傳達結構，退回照片的比例過高代表提示詞引導不夠
    _all_beats = (script["concept_beats"] + script["reflection_beats"]
                  + [b for d in script["dimensions"] for b in d["beats"]])
    _kinds = {}
    for _b in _all_beats:
        if isinstance(_b.get("diagram"), dict):
            _k = _b["diagram"].get("type", "?")
            _kinds[_k] = _kinds.get(_k, 0) + 1
    _n = sum(_kinds.values())
    print(f"📐 圖解覆蓋：{_n}/{len(_all_beats)} 段"
          + (f"（{', '.join(f'{k}×{v}' for k, v in sorted(_kinds.items()))}）" if _kinds else ""))

    # 3. 逐段生成語音旁白 + 畫面 + 合成片段
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 先依每段台詞生成專屬畫面；沒金鑰或生圖失敗都會退回 repo 內的本地素材
        images = {}
        if os.environ.get("OPENAI_API_KEY"):
            # 有圖解的段落在算圖時會優先畫圖解，那張生成圖根本不會出現在畫面上——
            # 所以直接跳過，不要花錢生一張必定被丟掉的圖。
            def _needs_image(beat):
                return not isinstance(beat.get("diagram"), dict)

            # 雜誌白版面的片頭是純文字（本集解決的問題），生了也不會出現在畫面上
            jobs = ([] if VIDEO_STYLE == "editorial" else
                    [("00_hook", script.get("hero_image_prompt") or script["concept_beats"][0].get("image_prompt"), "16:9")])
            for j, beat in enumerate(script["concept_beats"], 1):
                if _needs_image(beat):
                    jobs.append((f"01_concept_{j}", beat.get("image_prompt"), "4:5"))
            for d, dim in enumerate(script["dimensions"], 1):
                for j, beat in enumerate(dim["beats"], 1):
                    if _needs_image(beat):
                        jobs.append((f"02_dim{d}_{j}", beat.get("image_prompt"), "4:5"))
            for j, beat in enumerate(script["reflection_beats"], 1):
                if _needs_image(beat):
                    jobs.append((f"03_reflect_{j}", beat.get("image_prompt"), "4:5"))
            print(f"\n🖼️  依台詞生成畫面（{IMAGE_MODEL}，共 {len(jobs)} 張）")
            no_prompt = []
            for tag, prompt_text, aspect in jobs:
                if not prompt_text:
                    # 腳本沒給畫面描述，和「生圖失敗」是兩回事，要分開記
                    no_prompt.append(tag)
                    continue
                got = generate_beat_image(prompt_text, aspect, tmp / f"{tag}_gen.png")
                if got:
                    images[tag] = got
                    print(f"   ✅ {tag}")
            print(f"   生成 {len(images)}/{len(jobs)} 張，其餘用本地素材")
            if no_prompt:
                print(f"   ⚠️  有 {len(no_prompt)} 段腳本未提供 image_prompt：{', '.join(no_prompt)}")
        else:
            print("\n🖼️  未設定 GOOGLE_API_KEY，全部使用 repo 內素材")

        clip_paths = []
        chapters = []
        subtitles = []
        total_duration = 0.0

        def build_segment(tag, draw_fn, dialogue, label=None):
            nonlocal total_duration
            chapters.append((label or tag, total_duration))   # 起點＝先前累計長度
            seg_start = total_duration
            audio_path, cues = synthesize_dialogue(dialogue, tmp, tag)
            subtitles.extend((seg_start + a, seg_start + b, txt) for a, b, txt in cues)
            duration = get_audio_duration(audio_path)
            image_path = tmp / f"{tag}.png"
            anim = draw_fn(image_path)
            clip_path = tmp / f"{tag}_clip.mp4"
            if isinstance(anim, dict) and len(anim.get("states", [])) > 1:
                times = (mention_times(anim["labels"], cues, duration) if anim.get("labels")
                         else reveal_times([a for a, _, _ in cues], len(anim["states"]), duration))
                try:
                    render_segment_states(anim["states"], anim["transition"], times,
                                          audio_path, duration, clip_path)
                except RuntimeError as e:
                    # 動畫失敗不該讓整支影片失敗：退回靜態畫面
                    print(f"   ⚠️  {tag} 動畫合成失敗，改用靜態畫面：{str(e)[-160:]}")
                    render_segment_clip(image_path, audio_path, duration, clip_path)
            else:
                render_segment_clip(image_path, audio_path, duration, clip_path)
            clip_paths.append(clip_path)
            total_duration += duration
            print(f"🎬 {tag}  ⏱️  {duration:.1f}秒")

        # 第一幕：Hook 開場
        build_segment(
            "00_hook",
            lambda p: make_title_slide(script["video_title"], topic_tag, bold_path, reg_path, p,
                                       image_path=images.get("00_hook"),
                                       problem=script.get("problem_statement"),
                                       conclusion=script.get("conclusion"),
                                       savings=script.get("savings_estimate"),
                                       source=source_label(script.get("hook_source"), script.get("sources"))),
            script["hook_dialogue"], label="開場",
        )

        # 第二幕：核心觀念
        for j, beat in enumerate(script["concept_beats"], 1):
            chapter_idx += 1
            build_segment(
                f"01_concept_{j}",
                lambda p, beat=beat, idx=chapter_idx, tag=f"01_concept_{j}": make_chapter_slide(
                    idx, total_chapters, beat["title"], beat["bullets"], beat["icon"],
                    beat["photo"], bold_path, reg_path, p, image_path=images.get(tag),
                    diagram=beat.get("diagram"), bullet_icons=beat.get("bullet_icons"),
                    source=source_label(beat.get("source"), script.get("sources"))
                ),
                beat["dialogue"], label=beat["title"],
            )

        # 第三幕：三大維度案例拆解
        for d, dim in enumerate(script["dimensions"], 1):
            for j, beat in enumerate(dim["beats"], 1):
                chapter_idx += 1
                title = f"{dim['name']} · {beat['label']}"
                build_segment(
                    f"02_dim{d}_{j}",
                    lambda p, dim=dim, beat=beat, title=title, idx=chapter_idx, tag=f"02_dim{d}_{j}": make_chapter_slide(
                        idx, total_chapters, title, beat["bullets"], dim["icon"],
                        beat["photo"], bold_path, reg_path, p, image_path=images.get(tag),
                    diagram=beat.get("diagram"), bullet_icons=beat.get("bullet_icons"),
                    source=source_label(beat.get("source"), script.get("sources"))
                    ),
                    beat["dialogue"], label=title,
                )

        # 第四幕：深度反思與盲點警示
        for j, beat in enumerate(script["reflection_beats"], 1):
            chapter_idx += 1
            build_segment(
                f"03_reflect_{j}",
                lambda p, beat=beat, idx=chapter_idx, tag=f"03_reflect_{j}": make_chapter_slide(
                    idx, total_chapters, beat["title"], beat["bullets"], beat["icon"],
                    beat["photo"], bold_path, reg_path, p, image_path=images.get(tag),
                    diagram=beat.get("diagram"), bullet_icons=beat.get("bullet_icons"),
                    source=source_label(beat.get("source"), script.get("sources"))
                ),
                beat["dialogue"], label=beat["title"],
            )

        # 第五幕：Outro 結語（金句 + CTA 問句）
        build_segment(
            "99_outro",
            lambda p: make_cta_slide(
                script["outro_quote"], script["outro_cta_question"], bold_path, reg_path, p,
                sources=[f"[{x['id']}] {_src_name(x)}　{x.get('title', '')}" for x in script.get("sources") or []]
            ),
            script["outro_dialogue"], label="結語",
        )

        print(f"\n🎞️  共 {len(clip_paths)} 段，總長約 {total_duration/60:.1f} 分鐘")

        # 4. 串接所有片段
        video_path = tmp / f"hsinchan_{date_str}.mp4"
        concat_clips(clip_paths, video_path)

        # 5. 字幕：中文由時間軸直接產生，其他語言整批翻譯
        print(f"\n💬 產生字幕（{len(subtitles)} 句）")
        srt_files = {"zh-TW": build_srt(subtitles)}
        if SUBTITLE_LANGS:
            for lang, texts in translate_lines([c[2] for c in subtitles], SUBTITLE_LANGS).items():
                srt_files[lang] = build_srt(subtitles, texts)

        # 5b. Shorts：優先用腳本的 short 段落（問題 → 效益 → 執行步驟）；
        # 沒有或不合格時退回用開場 Hook。任何失敗都不影響長片發布。
        # 5a. 自訂縮圖：鉤子大字＋解方，手機上縮小也讀得到
        thumb_path = tmp / f"hsinchan_thumb_{date_str}.jpg"
        try:
            make_thumbnail(script["video_title"], bold_path, thumb_path, images.get("00_hook"))
        except Exception as e:                          # noqa: BLE001
            print(f"   ⚠️  縮圖製作失敗，改用 YouTube 自動縮圖：{str(e)[:200]}")
            alert(f"縮圖製作失敗：{str(e)[:200]}")
            thumb_path = None

        short_path = tmp / f"hsinchan_short_{date_str}.mp4"
        short_sh = None                                 # 腳本版短片的內容，供 Reels 說明使用
        try:
            if not SHORTS_ENABLED:
                # 2026-12-15 使用者取消週五短片：不產生、不上傳 Shorts 與 Facebook Reels
                raise _SkipShort()
            try:
                _check_short(script)
                make_short_from_script(script["short"], short_path, bold_path, reg_path, tmp)
                short_sh = script["short"]
            except ValueError as e:
                print(f"   ⚠️  short 段落不合格（{str(e)[:80]}），改用開場 Hook 製作 Shorts")
                hook_end = chapters[1][1] if len(chapters) > 1 else total_duration
                make_short(clip_paths[0], [c for c in subtitles if c[0] < hook_end],
                           script["video_title"], short_path, bold_path, reg_path, tmp)
        except _SkipShort:
            short_path = None
        except Exception as e:                          # noqa: BLE001
            print(f"   ⚠️  Shorts 製作失敗，本週略過：{str(e)[:200]}")
            alert(f"Shorts 製作失敗，本週沒有短片：{str(e)[:200]}")
            short_path = None

        if dry_run:
            import shutil
            out = Path(f"hsinchan_video_{date_str}.mp4")
            shutil.copy(video_path, out)
            for lang, body in srt_files.items():
                Path(f"hsinchan_video_{date_str}.{lang}.srt").write_text(body, encoding="utf-8")
            if short_path:
                shutil.copy(short_path, Path(f"hsinchan_short_{date_str}.mp4"))
            if thumb_path:
                shutil.copy(thumb_path, Path(f"hsinchan_thumb_{date_str}.jpg"))
            print(f"\n✅ Dry run 完成，影片儲存為：{out}")
            print(f"   字幕：{'、'.join(srt_files)}")
            if short_path:
                print(f"   Shorts：hsinchan_short_{date_str}.mp4")
            return

        # 6. 同時上傳 Facebook + YouTube
        print("\n── 上傳至各平台 ────────────────────────────")
        if UPLOAD_TEST:
            print("⚠️  上傳測試模式：YouTube 設為不公開、跳過 Facebook")
        publish_at = None if (UPLOAD_TEST or PUBLISH_NOW) else next_publish_time()
        if publish_at:
            print(f"🗓️  排程發布：{publish_at:%Y-%m-%d}（週{'一二三四五六日'[publish_at.weekday()]}）"
                  f"{publish_at:%H:%M} 台灣時間")
        description = build_description(script, chapters)
        fb_id = upload_video_to_facebook(str(video_path), description, publish_at)
        yt_id = upload_video_to_youtube(
            str(video_path), script["video_title"],
            description, topic_tag, date_str, publish_at
        )
        # 字幕軌必須在影片上傳完成、拿到 video_id 之後才能掛上去
        upload_captions(yt_id, srt_files)
        if yt_id and thumb_path:
            set_youtube_thumbnail(yt_id, thumb_path)
        if yt_id and not UPLOAD_TEST:
            try:
                add_to_show_playlist(yt_id)
            except Exception as e:                      # noqa: BLE001
                print(f"   ⚠️  加入播放清單失敗（影片不受影響）：{str(e)[:200]}")
                alert(f"加入 YouTube 播放清單失敗：{str(e)[:200]}")

        # Shorts 排在週五中午：同一集在週中再推一次，而且此時完整版已公開，
        # 短片說明欄的連結點得進去。立即發布模式則跟著立即上傳。
        # 同一支短片同時排上 Facebook Reels，兩邊各自失敗互不影響。
        if short_path and yt_id:
            short_at = ((publish_at + timedelta(days=2)).replace(hour=12)
                        if publish_at else None)
            try:
                upload_short_to_youtube(short_path, script["video_title"], yt_id, short_at)
            except Exception as e:                      # noqa: BLE001
                print(f"   ⚠️  Shorts 上傳失敗（長片不受影響）：{str(e)[:200]}")
                alert(f"YouTube Shorts 上傳失敗：{str(e)[:200]}")
            try:
                upload_reel_to_facebook(short_path, short_sh, script["video_title"], yt_id, short_at)
            except Exception as e:                      # noqa: BLE001
                print(f"   ⚠️  Facebook Reels 上傳失敗（長片不受影響）：{str(e)[:200]}")
                alert(f"Facebook Reels 上傳失敗：{str(e)[:200]}")

        # 把這一集寫下來，交由工作流程更新官網的影片頁。
        # 不在這裡直接改 HTML：產生頁面與產生影片是兩件事，
        # 分開才能單獨重建頁面而不必重跑整支影片。
        if yt_id and not UPLOAD_TEST:
            Path("_published.json").write_text(json.dumps({
                "id": yt_id,
                "title": script["video_title"],
                # 官網以實際上線時間為準：排程發布時，影片要到週三才公開，
                # 在那之前官網不能出現這一集，否則嵌入的是一支私人影片。
                "published": (publish_at or datetime.now(TW_TZ)).strftime("%Y-%m-%d"),
                "publish_at": (publish_at or datetime.now(TW_TZ)).isoformat(),
                "seconds": int(total_duration),
                "summary": (script.get("key_points") or [""])[0],
                # 以下供官網產生該集的文章頁。影片 Google 只看得到標題與說明，
                # 文字內容才是搜尋與 LLM 引用真正吃得到的東西。
                "intro": script["fb_caption"].split("#")[0].strip(),
                "problem": script.get("problem_statement", ""),
                "conclusion": script.get("conclusion", ""),
                "savings": script.get("savings_estimate", ""),
                "impact": script.get("system_impact", ""),
                "sources": script.get("sources", []),
                "key_points": script.get("key_points", []),
                "sop_steps": script.get("sop_steps", []),
                "benefits": script.get("benefits", []),
                "chapters": [[label, int(t)] for label, t in chapters],
                "tags": re.findall(r"#(\S+)", script["fb_caption"]),
                # 逐字稿：一集約四千字的完整論述，是 Google 與 LLM 能直接引用的
                # 內容主體。依章節分段，與 chapters 一一對應。
                "transcript": [
                    {"chapter": label, "t": int(t),
                     "lines": [[str(x["speaker"]), str(x["line"]).strip()] for x in dialogue]}
                    for (label, t), dialogue in zip(chapters, iter_dialogues(script))
                ],
            }, ensure_ascii=False), encoding="utf-8")
            print("📝 已記錄本集資訊，供官網影片頁更新")

        if SCRIPT_COST_USD:
            print(f"\n💲 腳本生成 {len(SCRIPT_COST_USD)} 次，合計 ≈ US${sum(SCRIPT_COST_USD):.2f}"
                  "（字幕、配圖、備援配音另計；實際帳單以 Console 為準）")

        if TTS_FALLBACK_LINES:
            print(f"\n⚠️  有 {len(TTS_FALLBACK_LINES)} 句改用 OpenAI 備援配音，"
                  "該段聲線與其餘不同。")
            print("   若持續發生，建議把預設配音來源改為 OpenAI。")
            alert(f"有 {len(TTS_FALLBACK_LINES)} 句改用 OpenAI 備援配音，該段聲線與其餘不同。")

        # 交給工作流程開 issue 通知（上傳測試不通知）
        if ALERTS and not UPLOAD_TEST:
            lines = [f"- {a}" for a in dict.fromkeys(ALERTS)]
            body = ["本週影片已排程發布，但有以下狀況需要處理：", "", *lines]
            if yt_id:
                body += ["", f"YouTube：https://youtu.be/{yt_id}"]
            Path("_alerts.md").write_text("\n".join(body) + "\n", encoding="utf-8")

        print(f"\n🎉 完成！" + (f"影片將於 {publish_at:%m/%d %H:%M} 自動發布" if publish_at
                               else f"{date_str} 影片已發布"))
        if fb_id: print(f"   Facebook Video ID : {fb_id}")
        if yt_id: print(f"   YouTube Video ID  : {yt_id}  (https://youtu.be/{yt_id})")

if __name__ == "__main__":
    main()
