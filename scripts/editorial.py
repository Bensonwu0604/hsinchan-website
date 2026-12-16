"""影片版面：雜誌白（2026-12-15 使用者從三種樣式中選定 C）

米白紙色底、襯線大標、單一紅色強調、右側資訊卡。與多數頻道的深色畫面
區隔最明顯，手機上小尺寸也讀得清楚。

所有函式只負責畫圖，素材載入與字型路徑由 generate_video 傳入，
這樣兩種樣式可以共用同一條管線，切換只看 VIDEO_STYLE。
"""
import re

from PIL import Image, ImageDraw, ImageFont, ImageEnhance

import diagrams

W, H = 1920, 1080
PAPER = (245, 241, 233)
CARD = (233, 227, 216)
INK = (22, 24, 28)
SOFT = (70, 66, 60)
MUTED = (110, 104, 96)
RULE = (210, 202, 190)
RED = (200, 16, 46)
BAR_GREY = (150, 140, 128)
WHITE = (255, 255, 255)

SHOW = "第一性原理拆解智慧製造"
BRAND = "欣晨工業 Hsin-Chan Industrial"
STEPS = ["質疑", "刪除", "簡化", "加速", "自動化"]
# 影片每段會緩慢放大到 104%（置中裁切），左右各被吃掉約 38px；邊距留 110 才不會貼邊
M = 110

# Shorts 用的配色（generate_video 的直式短片沿用）
SHORT_COLORS = {"bg": PAPER, "text": INK, "muted": MUTED, "accent": RED,
                "dot_off": RULE, "bar": RED}


def theme_diagrams():
    """圖解改成紙色卡片上的配色"""
    diagrams.BG = PAPER
    diagrams.ACCENT = RED
    diagrams.ACCENT_LT = RED
    diagrams.WHITE = INK
    diagrams.GRAY = MUTED
    diagrams.DARK_GRAY = RULE
    diagrams.BOX_FILL = (250, 247, 241)
    diagrams.BADGE_FILL = PAPER
    diagrams.TRACK = (222, 214, 201)
    diagrams.BAR_TEXT = WHITE


# ── 排字 ─────────────────────────────────────────────────────────────────
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-+/%°×]*|\s+|.")
_NO_LINE_START = set("，。、；：？！）」』…—,.;:?!)%")


def wrap(draw, text, font, max_w):
    """中英混排換行：英數字詞不拆開，標點不落在行首"""
    lines, cur = [], ""
    for tok in _TOKEN.findall(str(text)):
        if draw.textlength(cur + tok, font=font) <= max_w or not cur.strip():
            cur += tok
            continue
        if tok in _NO_LINE_START:
            cur += tok
            lines.append(cur.rstrip())
            cur = ""
            continue
        lines.append(cur.rstrip())
        cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


def text_block(draw, xy, text, font, fill, max_w, lh, dry=False):
    x, y = xy
    for line in wrap(draw, text, font, max_w):
        if not dry:
            draw.text((x, y), line, font=font, fill=fill)
        y += lh
    return y


# 數字與單位（金額、時間、比例、數量）：在文字裡用紅色粗體標出來，一眼看到重點數字
NUM_RE = re.compile(r"(?:NT\$|US\$|\$)?\d[\d,]*(?:\.\d+)?(?:\s?[–~-]\s?\d[\d,]*(?:\.\d+)?)?"
                    r"\s?(?:%|％|萬|億|千|百|秒|分鐘|小時|天|週|個月|年|件|台|家|次|倍|°C|℃|mm|μm|ppm|元|片|顆|組|條)*")
BADGE_BG = (250, 230, 232)
# 換行時把「數字＋單位」當成一個整體（以前會斷成「1,」「500 萬」）
_TOKEN = re.compile(NUM_RE.pattern + r"|[A-Za-z][A-Za-z0-9.\-+/%°×]*|\s+|.")


def rich_line(draw, xy, line, font, num_font, fill, num_fill=RED):
    """一行文字逐段畫：數字用紅色粗體，其餘照常"""
    x, y = xy
    pos = 0
    for m in NUM_RE.finditer(line):
        if m.start() > pos:
            seg = line[pos:m.start()]
            draw.text((x, y), seg, font=font, fill=fill)
            x += draw.textlength(seg, font=font)
        draw.text((x, y), m.group(0), font=num_font, fill=num_fill)
        x += draw.textlength(m.group(0), font=num_font)
        pos = m.end()
    if pos < len(line):
        draw.text((x, y), line[pos:], font=font, fill=fill)


def rich_block(draw, xy, text, font, num_font, fill, max_w, lh):
    x, y = xy
    for line in wrap(draw, text, num_font, max_w):     # 用粗體量寬度，數字變粗也不會超出
        rich_line(draw, (x, y), line, font, num_font, fill)
        y += lh
    return y


def icon_badge(draw, cx, cy, r, name, fill=RED, bg=BADGE_BG):
    """圓形圖示徽章；沒有圖示字型或名稱時畫一個小紅點"""
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=bg)
    if name and diagrams._ICON_FN is not None:
        diagrams._ICON_FN(draw, name, cx, cy, r * 0.62, fill)
    else:
        draw.ellipse([cx - r * 0.28, cy - r * 0.28, cx + r * 0.28, cy + r * 0.28], fill=fill)


def fit(draw, text, path, max_w, max_lines, start, stop):
    """由大到小試字級，回傳能在 max_lines 行內排下的字型"""
    for size in range(start, stop - 1, -2):
        f = ImageFont.truetype(path, size)
        lines = wrap(draw, text, f, max_w)
        # 最後一行只剩一兩個字很難看（「…卡在／哪」），再縮一號讓斷行平均
        orphan = len(lines) > 1 and len(lines[-1].strip()) <= 2
        if len(lines) <= max_lines and not orphan:
            return f
    return ImageFont.truetype(path, stop)


def _header(d, bold, right=""):
    d.text((M, 64), SHOW, font=ImageFont.truetype(bold, 28), fill=INK)
    if right:
        f = ImageFont.truetype(bold, 28)
        d.text((W - M - d.textlength(right, font=f), 64), right, font=f, fill=RED)
    d.line([(M, 118), (W - M, 118)], fill=INK, width=2)


def _ellipsize(d, text, font, max_w):
    if d.textlength(text, font=font) <= max_w:
        return text
    while text and d.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


def _footer(d, reg, progress=None, source=None):
    y = H - 100
    d.line([(M, y), (W - M, y)], fill=RULE, width=2)
    if progress is not None:
        d.line([(M, y), (M + int((W - 2 * M) * progress), y)], fill=RED, width=4)
    f = ImageFont.truetype(reg, 24)
    d.text((M, y + 18), BRAND, font=f, fill=MUTED)
    if source:
        # 這一頁數字的出處，靠右放在頁尾：引用來源或欣晨估算
        txt = _ellipsize(d, source, f, W - 2 * M - d.textlength(BRAND, font=f) - 80)
        x = W - M - d.textlength(txt, font=f)
        head = txt[:4] if txt[:4] in ("資料來源", "欣晨估算") else ""   # 開頭四字用紅色，一眼看出這是出處
        if head:
            d.text((x, y + 18), head, font=f, fill=RED)
            x += d.textlength(head, font=f)
        d.text((x, y + 18), txt[len(head):], font=f, fill=SOFT)


def _paste_cover(img, src, box):
    """照片鋪滿卡片（置中裁切），保留自然色，只略降飽和度與紙色協調"""
    x, y, w, h = box
    src = ImageEnhance.Color(src.convert("RGB")).enhance(0.85)
    s = max(w / src.width, h / src.height)
    r = src.resize((max(int(src.width * s), w), max(int(src.height * s), h)), Image.LANCZOS)
    l, t = (r.width - w) // 2, (r.height - h) // 2
    img.paste(r.crop((l, t, l + w, t + h)), (x, y))


def _paste_contain(img, src_rgba, box):
    x, y, w, h = box
    s = src_rgba.copy()
    s.thumbnail((int(w * 0.8), int(h * 0.7)), Image.LANCZOS)
    img.paste(s, (x + (w - s.width) // 2, y + (h - s.height) // 2), s)


# ── 片頭 ─────────────────────────────────────────────────────────────────
def title_slide(title, tag, problem, bold, reg, serif, out_path, conclusion=None, savings=None, source=None):
    if problem and (conclusion or savings):
        return _conclusion_first(title, tag, problem, conclusion, savings, bold, reg, serif, out_path, source)
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    _header(d, bold, f"#{tag}" if tag else "")

    big_text = problem or title
    f_big = fit(d, big_text, serif, W - 2 * M, 3, 108, 72)
    lh_big = int(f_big.size * 1.28)
    f_sub = ImageFont.truetype(reg, 44)
    sub = title if problem else ""

    # 整塊垂直置中在頁首與頁尾之間
    h = 60 + len(wrap(d, big_text, f_big, W - 2 * M)) * lh_big
    if sub:
        h += 40 + len(wrap(d, sub, f_sub, W - 2 * M - 120)) * 62
    y = 140 + max(0, (H - 100 - 140 - h) // 2)

    d.text((M, y), "本集解決" if problem else "本集主題", font=ImageFont.truetype(bold, 36), fill=RED)
    y = text_block(d, (M, y + 60), big_text, f_big, INK, W - 2 * M, lh_big)
    if sub:
        d.line([(M, y + 24), (M + 220, y + 24)], fill=RED, width=5)
        text_block(d, (M, y + 50), sub, f_sub, SOFT, W - 2 * M - 120, 62)
    _footer(d, reg)
    img.save(out_path)


def _conclusion_first(title, tag, problem, conclusion, savings, bold, reg, serif, out_path, source=None):
    """結論先說的片頭：問題（多少錢）→ 一句話解法 → 預估可省多少"""
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    _header(d, bold, f"#{tag}" if tag else "")
    width = W - 2 * M
    f_p = fit(d, problem, serif, width, 2, 92, 60)
    lh_p = int(f_p.size * 1.28)
    f_c = fit(d, conclusion or "", bold, width - 160, 2, 46, 34)
    lh_c = int(f_c.size * 1.4)
    f_s = ImageFont.truetype(bold, 40)
    f_lab = ImageFont.truetype(bold, 32)
    n_p = len(wrap(d, problem, f_p, width))
    n_c = len(wrap(d, conclusion, f_c, width - 160)) if conclusion else 0
    h = 52 + n_p * lh_p + (50 + n_c * lh_c if n_c else 0) + (110 if savings else 0)
    y = 140 + max(0, (H - 100 - 140 - h) // 2)

    icon_badge(d, M + 20, y + 20, 22, "warning")
    d.text((M + 54, y), "本集解決", font=f_lab, fill=RED)
    y = rich_block(d, (M, y + 52), problem, f_p, f_p, INK, width, lh_p)
    if conclusion:
        y += 30
        icon_badge(d, M + 20, y + 26, 22, "lightbulb")
        d.text((M + 54, y + 6), "結論", font=f_lab, fill=RED)
        y = text_block(d, (M + 160, y), conclusion, f_c, INK, width - 160, lh_c)
    if savings:
        y += 34
        txt = f"　　預估可省　{savings}"
        bw = d.textlength(txt, font=f_s) + 64
        d.rectangle([M, y, M + bw, y + 76], fill=RED)
        d.text((M + 32, y + 14), txt, font=f_s, fill=WHITE)
        icon_badge(d, M + 58, y + 38, 24, "savings", fill=RED, bg=WHITE)
    _footer(d, reg, source=source)
    img.save(out_path)


# ── 章節 ─────────────────────────────────────────────────────────────────
def chapter_slide(index, total, title, bullets, bold, reg, serif, out_path,
                  diagram=None, visual=None, reveal=None, n_states=1, bullet_icons=None, source=None):
    """visual：(圖片, 種類)，種類為 photo 或 cad；diagram 優先於 visual

    reveal＝第幾個動畫狀態（1 起算，共 n_states 個）：圖解只畫前 reveal 個元素，
    條列依比例逐條出現。None 表示完整畫面。
    """
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    _header(d, bold, f"CHAPTER {index:02d} / {total:02d}")

    head, _, kicker = str(title).partition(" · ")
    scale = head[0] if head[:2] in ("點：", "線：", "面：") else None
    headline = head[2:].strip() if scale else head

    # 右側資訊卡
    card = (1100, 160, W - M - 1100, H - 100 - 40 - 160)
    cx, cy, cw, ch = card
    d.rectangle([cx, cy, cx + cw, cy + ch], fill=CARD)
    drawn = bool(diagram) and diagrams.draw_diagram(
        img, diagram, cx, W, H, bold, rect=(cx + 50, cy + 60, cw - 100, ch - 120), reveal=reveal)
    if not drawn and visual is not None:
        src, kind = visual
        if kind == "cad":
            _paste_contain(img, src, card)
        else:
            _paste_cover(img, src, card)
    d = ImageDraw.Draw(img)

    # 左欄：章節號 → 尺度 → 小標 → 大標 → 條列
    col_w = cx - M - 90
    f_num = ImageFont.truetype(bold, 150)
    d.text((M - 6, 140), f"{index:02d}", font=f_num, fill=RED)
    num_w = d.textlength(f"{index:02d}", font=f_num)
    if scale:
        f_scale = ImageFont.truetype(serif, 92)
        sx = M + num_w + 40
        d.text((sx, 168), scale, font=f_scale, fill=INK)
        tx = sx + d.textlength(scale, font=f_scale) + 26
        f_seq = ImageFont.truetype(bold, 30)
        for i, s in enumerate("點線面"):
            if i:
                d.text((tx, 214), "→", font=f_seq, fill=RULE)
                tx += d.textlength("→ ", font=f_seq)
            d.text((tx, 214), s, font=f_seq, fill=INK if s == scale else MUTED)
            tx += d.textlength(s + " ", font=f_seq)

    y = 350
    if kicker:
        d.text((M, y), kicker, font=ImageFont.truetype(bold, 34), fill=RED)
        y += 64
    f_head = fit(d, headline, serif, col_w, 3, 64, 46)
    y = text_block(d, (M, y), headline, f_head, INK, col_w, int(f_head.size * 1.3)) + 14

    # 五步列：拆解頁亮「質疑、刪除」，欣晨解法頁亮「簡化、加速、自動化」
    if "第一性原理" in kicker:
        active_steps = ("質疑", "刪除")
    elif "解法" in kicker or "簡化" in kicker:
        active_steps = ("簡化", "加速", "自動化")
    else:
        active_steps = ()
    show_steps = bool(active_steps)
    bottom = H - 100 - (110 if show_steps else 40)
    # 條列字級依剩餘高度縮放，確保不壓到五步列或頁尾
    for size in range(42, 27, -2):
        f_b = ImageFont.truetype(reg, size)
        lh = int(size * 1.5)
        need = sum(26 + len(wrap(d, b, f_b, col_w - 80)) * lh for b in bullets)
        if y + need <= bottom:
            break
    # 版面高度用全部條列量過；動畫狀態只畫出到目前該出現的那幾條，位置不會跳動
    visible = len(bullets) if reveal is None else max(1, round(len(bullets) * reveal / max(n_states, 1)))
    f_bb = ImageFont.truetype(bold, f_b.size)
    icons = list(bullet_icons or [])
    for k, b in enumerate(bullets[:visible]):
        d.line([(M, y + 12), (M + col_w, y + 12)], fill=RULE, width=1)
        y += 26
        r = min(26, int(lh * 0.42))
        icon_badge(d, M + r, y + lh // 2, r, icons[k] if k < len(icons) else None)
        y = rich_block(d, (M + 2 * r + 22, y), b, f_b, f_bb, INK, col_w - 80, lh)

    if show_steps:
        f_st = ImageFont.truetype(bold, 30)
        x = M
        for s in STEPS:
            on = s in active_steps
            d.text((x, H - 100 - 70), s, font=f_st, fill=RED if on else MUTED)
            if on:
                d.line([(x, H - 100 - 26), (x + d.textlength(s, font=f_st), H - 100 - 26)], fill=RED, width=3)
            x += d.textlength(s, font=f_st) + 34

    _footer(d, reg, progress=index / max(total, 1), source=source)
    img.save(out_path)


# ── 結語 ─────────────────────────────────────────────────────────────────
def cta_slide(quote, cta_question, bold, reg, serif, out_path, sources=None):
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    _header(d, bold, "THANK YOU")

    # 本集資料來源：最多列 4 則，其餘看說明欄
    srcs = [s for s in (sources or []) if s]
    shown = srcs[:4]
    f_src = ImageFont.truetype(reg, 26)
    lh_src = 40
    src_h = (44 + 56 + len(shown) * lh_src) if shown else 0

    box_h = 170
    box_y = H - 100 - 36 - box_h
    q = f"「{quote}」"
    f_cta = ImageFont.truetype(reg, 38)
    for start in (70, 62, 54, 48, 44):                  # 來源多時金句字級往下縮，聯絡資訊位置不動
        f_q = fit(d, q, serif, 1500, 3, start, 40)
        lh_q = int(f_q.size * 1.32)
        need = 62 + len(wrap(d, q, f_q, 1500)) * lh_q + 20 + len(wrap(d, cta_question, f_cta, 1500)) * 56
        if 180 + need + src_h <= box_y - 24:
            break
    y = 180
    d.text((M, y), "本集一句話", font=ImageFont.truetype(bold, 34), fill=RED)
    y = text_block(d, (M, y + 62), q, f_q, INK, 1500, lh_q) + 20
    y = text_block(d, (M, y), cta_question, f_cta, SOFT, 1500, 56)

    if shown:
        y += 44
        f_lab = ImageFont.truetype(bold, 28)
        d.text((M, y), "本集資料來源", font=f_lab, fill=RED)
        more = f"共 {len(srcs)} 則・完整連結見影片說明欄" if len(srcs) > len(shown) else "完整連結見影片說明欄"
        d.text((M + d.textlength("本集資料來源", font=f_lab) + 28, y + 2), more, font=f_src, fill=MUTED)
        y += 56
        for s in shown:
            d.text((M, y), _ellipsize(d, s, f_src, W - 2 * M), font=f_src, fill=SOFT)
            y += lh_src

    box_y = max(y + 24, box_y)
    d.rectangle([M, box_y, W - M, box_y + box_h], fill=CARD)
    f_i = ImageFont.truetype(bold, 36)
    f_s = ImageFont.truetype(reg, 30)
    d.text((M + 40, box_y + 28), "www.hsinchan.com", font=f_i, fill=INK)
    d.text((M + 40, box_y + 80), "03-381-4497　｜　hc3814497@gmail.com", font=f_s, fill=SOFT)
    d.text((M + 40, box_y + 124), "欣晨工業有限公司　台灣桃園 · 1996 年創立", font=f_s, fill=MUTED)
    d.text((W - M - 40 - d.textlength("每 10 天一集", font=f_i), box_y + 28), "每 10 天一集", font=f_i, fill=RED)
    _footer(d, reg)
    img.save(out_path)


# ── YouTube 縮圖 ─────────────────────────────────────────────────────────
def thumbnail(title, bold, serif, out_path):
    """1280×720：鉤子用襯線大字、解方放紅底白字色塊，與片頭同一套語彙"""
    m = re.match(r"(.+?[：？?])\s*(.+)", title)
    hook, answer = (m.group(1).rstrip("："), m.group(2)) if m else (title, "")
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 18], fill=RED)
    d.text((M, 70), SHOW, font=ImageFont.truetype(bold, 50), fill=INK)
    f_h = fit(d, hook, serif, W - 2 * M, 3, 176, 104)
    y = text_block(d, (M, 170), hook, f_h, INK, W - 2 * M, int(f_h.size * 1.16))
    if answer:
        f_a = fit(d, answer, bold, W - 2 * M - 60, 2, 70, 48)
        lines = wrap(d, answer, f_a, W - 2 * M - 60)
        lh = int(f_a.size * 1.32)
        bw = max(d.textlength(l, font=f_a) for l in lines) + 60
        d.rectangle([M, y + 30, M + bw, y + 30 + lh * len(lines) + 34], fill=RED)
        for k, line in enumerate(lines):
            d.text((M + 30, y + 46 + k * lh), line, font=f_a, fill=WHITE)
    d.text((M, H - 110), BRAND, font=ImageFont.truetype(bold, 40), fill=MUTED)
    img.resize((1280, 720), Image.LANCZOS).save(out_path, "JPEG", quality=90)
