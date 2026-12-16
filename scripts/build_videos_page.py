#!/usr/bin/env python3
"""由 videos.json 產生官網的影片相關頁面

產出：
  videos.html          全部集數列表
  video-<id>.html      每一集的文章頁（重點、SOP、效益、章節、嵌入影片）
  index.html           首頁「最新一集」區塊（只改標記之間的內容）
  sitemap.xml          補上各集文章頁
  feed.xml             Atom 訂閱源
  llms.txt / llms-full.txt  標記之間的集數清單

為什麼每集要有文章頁：影片對搜尋引擎只露出標題與說明，每集腳本裡
的重點、SOP 與效益才是能被搜尋、被 LLM 引用的實質內容。一集影片
因此變成一篇可索引的文章，並把觀眾留在官網而不是送去 YouTube。

所有頁面都是靜態 HTML——搜尋引擎對 JS 渲染內容的索引不可靠。
導覽列與頁尾從 services.html 原樣取用，再把「影片」設為目前頁。

用法：
  python build_videos_page.py                       只重建頁面
  python build_videos_page.py --from-json FILE      由工作流程寫出的單集資料新增一集
  python build_videos_page.py --add ID --title ...  手動新增
"""

import argparse
import html
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "videos.json"
TEMPLATE = ROOT / "services.html"
INDEX = ROOT / "index.html"
SITEMAP = ROOT / "sitemap.xml"
BASE = "https://www.hsinchan.com/"
CHANNEL = "https://www.youtube.com/@欣晨工業有限公司"
# 頻道的永久網址。@帳號代稱可以改名，UC 開頭的頻道 ID 不會變。
CHANNEL_PERMANENT = "https://www.youtube.com/channel/UC4AcgKzO2uL9CyxEfzv3hMQ"
FB_PAGE = "https://www.facebook.com/profile.php?id=100069099361989"
FEED = ROOT / "feed.xml"
LLMS = [ROOT / "llms.txt", ROOT / "llms-full.txt"]
MARK_START = "<!-- LATEST-EPISODE:START -->"
MARK_END = "<!-- LATEST-EPISODE:END -->"
LLMS_START = "<!-- EPISODES:START -->"
LLMS_END = "<!-- EPISODES:END -->"
# 逐字稿的講者標示。腳本裡兩位主持人只有代號，沒有名字
SPEAKERS = {"A": "主持人 A", "B": "主持人 B"}

CHECK_SVG = ('<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" '
             'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" '
             'aria-hidden="true"><path d="m4 10.5 4 4 8-9"/></svg>')

FONT_CSS = ("https://fonts.googleapis.com/css2?family=Barlow+Condensed:"
            "wght@300;400;500;600;700;800&family=Noto+Sans+TC:wght@400;700&display=swap")
# 字型 CSS 以 media="print" 非阻塞載入，main.js 載入後切回 all（CSP 不允許行內 onload）
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">\n'
         '  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
         f'  <link href="{FONT_CSS}" rel="stylesheet" media="print" data-async-css>\n'
         f'  <noscript><link href="{FONT_CSS}" rel="stylesheet"></noscript>\n'
         '  <link rel="stylesheet" href="style.css">')

e = html.escape


# ── 資料 ──────────────────────────────────────────────────────────────────
def load():
    if DATA.exists():
        return json.loads(DATA.read_text(encoding="utf-8"))
    return {"show": "第一性原理拆解智慧製造",
            "show_en": "First Principles of Smart Manufacturing",
            "episodes": []}


def save(db):
    DATA.write_bytes(json.dumps(db, ensure_ascii=False, indent=2)
                     .replace("\r\n", "\n").encode("utf-8"))


def add_episode(db, ep):
    if any(x["id"] == ep["id"] for x in db["episodes"]):
        print(f"   已存在，略過：{ep['id']}")
        return False
    db["episodes"].append(ep)
    db["episodes"].sort(key=lambda x: x["published"], reverse=True)
    return True


def is_live(ep):
    """沒有 publish_at 的舊資料一律視為已上線"""
    at = ep.get("publish_at")
    if not at:
        return True
    return datetime.fromisoformat(at) <= datetime.now(timezone.utc)


def number_episodes(db):
    """集數依發布先後編號，最舊的是 EP.1"""
    for n, ep in enumerate(sorted(db["episodes"], key=lambda x: x["published"]), 1):
        ep["no"] = n


# ── 共用片段 ──────────────────────────────────────────────────────────────
def iso_duration(sec):
    m, s = divmod(int(sec), 60)
    return f"PT{m}M{s}S" if s else f"PT{m}M"


def mmss(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}"


def page_url(ep):
    return f"video-{ep['id']}.html"


def chrome():
    """導覽列與頁尾，並把「影片」設成目前頁"""
    s = TEMPLATE.read_text(encoding="utf-8")
    header = s[s.index("<header"):s.index("</header>") + len("</header>")]
    footer = s[s.index("<footer"):]
    header = re.sub(r'class="nav__link nav__link--active"', 'class="nav__link"', header)
    header = header.replace(
        '<a href="videos.html" class="nav__link"',
        '<a href="videos.html" class="nav__link nav__link--active"')
    return header, footer


def ld_block(obj):
    s = json.dumps(obj, ensure_ascii=False, indent=2)
    return "\n".join("  " + l if l.strip() else l for l in s.split("\n"))


def video_object(ep):
    vo = {
        "@type": "VideoObject",
        "@id": f"https://www.youtube.com/watch?v={ep['id']}",
        "name": ep["title"],
        "description": ep.get("intro") or ep.get("summary") or ep["title"],
        "uploadDate": ep["published"],
        "duration": iso_duration(ep["seconds"]),
        "thumbnailUrl": f"https://i.ytimg.com/vi/{ep['id']}/maxresdefault.jpg",
        "embedUrl": f"https://www.youtube.com/embed/{ep['id']}",
        "contentUrl": f"https://www.youtube.com/watch?v={ep['id']}",
        "inLanguage": "zh-TW",
        "publisher": {"@type": "Organization", "name": "欣晨工業有限公司", "url": BASE},
    }
    # 章節標成 Clip，Google 可在搜尋結果顯示「重要時刻」
    ch = ep.get("chapters") or []
    if len(ch) >= 2:
        vo["hasPart"] = [
            {"@type": "Clip", "name": label, "startOffset": t,
             "endOffset": ch[i + 1][1] if i + 1 < len(ch) else int(ep["seconds"]),
             "url": f"https://www.youtube.com/watch?v={ep['id']}&t={t}s"}
            for i, (label, t) in enumerate(ch)
        ]
    # 逐字稿：VideoObject 的標準欄位，搜尋引擎與 LLM 不必看影片也能讀到整集內容
    if ep.get("transcript"):
        vo["transcript"] = transcript_text(ep)
    # 引用來源：讓搜尋引擎與 LLM 知道本集數字的依據
    if ep.get("sources"):
        vo["citation"] = [{"@type": "CreativeWork", "name": x.get("title") or x["url"], "url": x["url"]}
                          for x in ep["sources"] if str(x.get("url", "")).startswith("http")]
    return vo


def transcript_text(ep):
    return "\n".join(line for ch in ep.get("transcript") or [] for _, line in ch["lines"])


def head(title, desc, canonical, ld, og_image=f"{BASE}Logo.jpg"):
    return f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="description" content="{e(desc)}">
  <meta name="author" content="欣晨工業有限公司">
  <link rel="icon" href="/favicon.ico" sizes="48x48">
  <link rel="icon" type="image/png" href="/favicon-192.png" sizes="192x192">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <link rel="canonical" href="{canonical}">

  <meta property="og:type" content="website">
  <meta property="og:title" content="{e(title)}">
  <meta property="og:description" content="{e(desc)}">
  <meta property="og:url" content="{canonical}">
  <meta property="og:image" content="{og_image}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{e(title)}">
  <meta name="twitter:description" content="{e(desc)}">

  <title>{e(title)}</title>
  <link rel="alternate" type="application/atom+xml" title="第一性原理拆解智慧製造" href="{BASE}feed.xml">

  <script type="application/ld+json">
{ld}
  </script>
  {FONTS}
</head>"""


def card(ep):
    t = e(ep["title"])
    return f"""          <article class="video-card">
            <a class="video-card__thumb" href="{page_url(ep)}" aria-label="{t}">
              <img src="https://i.ytimg.com/vi/{ep['id']}/hqdefault.jpg"
                   alt="" loading="lazy" width="480" height="360">
              <span class="video-card__play" aria-hidden="true">▶</span>
              <span class="video-card__dur">{mmss(ep['seconds'])}</span>
            </a>
            <div class="video-card__body">
              <span class="video-card__date">EP.{ep['no']}　<time datetime="{ep['published']}">{ep['published']}</time></span>
              <h3 class="video-card__title"><a href="{page_url(ep)}">{t}</a></h3>
            </div>
          </article>"""


# ── 列表頁 ────────────────────────────────────────────────────────────────
def build_index(db, header, footer):
    eps = db["episodes"]
    ld = ld_block({"@context": "https://schema.org", "@graph": [
        {"@type": "CollectionPage", "@id": f"{BASE}videos.html", "url": f"{BASE}videos.html",
         "name": f"{db['show']}｜欣晨工業",
         "description": "欣晨工業每週發布的智慧製造教學影片，以第一性原理拆解製造現場的實際問題。",
         "inLanguage": "zh-TW"},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "首頁", "item": BASE},
            {"@type": "ListItem", "position": 2, "name": "影片", "item": f"{BASE}videos.html"}]},
        {"@type": "ItemList", "name": db["show"], "numberOfItems": len(eps),
         "itemListElement": [{"@type": "ListItem", "position": i,
                              "url": f"{BASE}{page_url(ep)}",
                              "item": video_object(ep)}
                             for i, ep in enumerate(eps, 1)]},
    ]})
    cards = "\n".join(card(ep) for ep in eps) or \
        '          <p class="svc-section-lead">第一集即將發布，敬請期待。</p>'

    return head(f"{db['show']}｜欣晨工業有限公司",
                f"欣晨工業每週發布的智慧製造教學影片《{db['show']}》。以第一性原理拆解製造現場的實際問題，附繁中、英文字幕。",
                f"{BASE}videos.html", ld) + f"""
<body>
  <a href="#main-content" class="skip-link">跳到主要內容 / Skip to content</a>
  {header}
  <main id="main-content">

    <section class="page-banner" aria-labelledby="page-title">
      <div class="page-banner__bg" aria-hidden="true"></div>
      <div class="container">
        <div class="page-banner__content" data-reveal>
          <p class="section-eyebrow">FIRST PRINCIPLES OF SMART MFG</p>
          <h1 class="page-banner__title" id="page-title">{e(db['show'])}</h1>
          <p class="page-banner__lead">每 10 天一集，不講名詞、不賣設備。用第一性原理把智慧製造拆回物理與成本的本質，再依「質疑、刪除、簡化、加快、自動化」的順序談該怎麼做。每集附繁體中文、English 字幕。</p>
          <div class="page-banner__actions">
            <a href="{CHANNEL}" class="btn btn--accent" target="_blank" rel="noopener" data-i18n="ep_subscribe">訂閱 YouTube 頻道</a>
            <a href="contact.html" class="btn btn--outline" data-i18n="nav_contact">聯絡我們</a>
          </div>
        </div>
      </div>
    </section>

    <section class="section prod-detail" id="episodes" aria-labelledby="ep-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow">EPISODES</p>
          <h2 class="section-title" id="ep-title" data-i18n="ep_all">全部集數</h2>
        </header>
        <div class="video-grid" data-reveal>
{cards}
        </div>
      </div>
    </section>

    <section class="section prod-detail prod-detail--alt" id="why" aria-labelledby="why-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow">WHY THIS SHOW</p>
          <h2 class="section-title" id="why-title">我們為什麼做這個節目</h2>
        </header>
        <p class="svc-section-lead" data-reveal>自動化的失敗，多半不是技術不夠好，而是順序做反了——先買設備，才想清楚要解決什麼。我們做了三十年精密製造，看過太多從第五步開始的案子。</p>
        <ul class="svc-deliver" role="list" data-reveal>
          <li class="svc-deliver__item">{CHECK_SVG}
            <span><b>先講結論與金額</b>　每集挑 20 個未來產業中損失最大的問題，開場就說清楚每年損失多少、怎麼解、預估能省多少。</span></li>
          <li class="svc-deliver__item">{CHECK_SVG}
            <span><b>明天就能開始的 SOP</b>　每集附執行步驟與預期效益，依五步演算法排序。</span></li>
          <li class="svc-deliver__item">{CHECK_SVG}
            <span><b>中英字幕</b>　繁體中文與 English，方便跨國供應鏈的夥伴一起看。</span></li>
          <li class="svc-deliver__item">{CHECK_SVG}
            <span><b>點、線、面的解決方案</b>　從關鍵設備、整條產線到全廠與供應鏈，說明欣晨實際用哪些設備與服務解決，不誇大、不編造案例。</span></li>
        </ul>
      </div>
    </section>

  </main>
  {footer}
"""


# ── 單集文章頁 ────────────────────────────────────────────────────────────
def build_episode(db, ep, header, footer, prev_ep, next_ep):
    url = f"{BASE}{page_url(ep)}"
    title = ep["title"]
    desc = (ep.get("intro") or ep.get("summary") or title)[:150]
    ld = ld_block({"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "@id": url, "url": url, "name": title, "inLanguage": "zh-TW",
         "isPartOf": {"@id": f"{BASE}videos.html"},
         "mainEntity": {"@id": f"https://www.youtube.com/watch?v={ep['id']}"}},
        video_object(ep),
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "首頁", "item": BASE},
            {"@type": "ListItem", "position": 2, "name": "影片", "item": f"{BASE}videos.html"},
            {"@type": "ListItem", "position": 3, "name": title, "item": url}]},
    ]})

    def section(sid, eyebrow, key, label, body, alt):
        return f"""
    <section class="section prod-detail{' prod-detail--alt' if alt else ''}" id="{sid}" aria-labelledby="{sid}-title">
      <div class="container ep-article">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow">{eyebrow}</p>
          <h2 class="section-title" id="{sid}-title" data-i18n="{key}">{label}</h2>
        </header>
{body}
      </div>
    </section>"""

    blocks, alt = [], False
    if ep.get("key_points"):
        items = "\n".join(f"          <li>{e(p)}</li>" for p in ep["key_points"])
        blocks.append(section("points", "KEY POINTS", "ep_keypoints", "本集重點",
                              f'        <ol class="ep-points" data-reveal>\n{items}\n        </ol>', alt))
        alt = not alt
    if ep.get("sop_steps"):
        items = "\n".join(
            f'          <li class="prod-detail__type-item"><strong>STEP {i}</strong><p>{e(s)}</p></li>'
            for i, s in enumerate(ep["sop_steps"], 1))
        blocks.append(section("sop", "SOP", "ep_sop", "導入 SOP：明天就能開始",
                              '        <p class="svc-section-lead" data-reveal>依馬斯克五步演算法排序：質疑 → 刪除 → 簡化 → 加快 → 自動化。先做前面，自動化放最後。</p>\n'
                              f'        <ul class="prod-detail__type-list" role="list" data-reveal>\n{items}\n        </ul>', alt))
        alt = not alt
    if ep.get("benefits"):
        items = "\n".join(f'          <li class="svc-deliver__item">{CHECK_SVG}\n            <span>{e(b)}</span></li>'
                          for b in ep["benefits"])
        blocks.append(section("benefits", "BENEFITS", "ep_benefits", "執行效益",
                              f'        <ul class="svc-deliver" role="list" data-reveal>\n{items}\n        </ul>', alt))
        alt = not alt
    if ep.get("chapters"):
        items = "\n".join(
            f'          <li><a href="https://www.youtube.com/watch?v={ep["id"]}&amp;t={t}s" target="_blank" rel="noopener">'
            f'<span class="ep-chapters__time">{mmss(t)}</span>{e(label)}</a></li>'
            for label, t in ep["chapters"])
        blocks.append(section("chapters", "CHAPTERS", "ep_chapters", "章節",
                              f'        <ol class="ep-chapters" role="list" data-reveal>\n{items}\n        </ol>', alt))
        alt = not alt
    srcs = [x for x in ep.get("sources") or [] if str(x.get("url", "")).startswith("http")]
    if srcs:
        items = "\n".join(
            f'          <li><a href="{e(x["url"])}" target="_blank" rel="noopener nofollow">'
            f'<span class="ep-chapters__time">[{int(x["id"])}]</span>'
            f'{e(x.get("title") or x["url"])}{e("（" + "，".join(v for v in (x.get("publisher"), x.get("date")) if v) + "）") if (x.get("publisher") or x.get("date")) else ""}</a></li>'
            for x in srcs)
        blocks.append(section("sources", "SOURCES", "ep_sources", "資料來源",
                              f'        <ol class="ep-chapters" role="list" data-reveal>\n{items}\n        </ol>', alt))
        alt = not alt
    if ep.get("transcript"):
        # 收在 <details> 裡：頁面不會被四千字的逐字稿撐長，
        # 但內容仍在 HTML 中，搜尋引擎與 LLM 都讀得到。
        parts = []
        for ch in ep["transcript"]:
            lines = "\n".join(
                f'            <p>{"<b>" + SPEAKERS.get(who, e(who)) + "：</b>" if who else ""}{e(line)}</p>'
                for who, line in ch["lines"])
            parts.append(
                f'          <h3 class="ep-transcript__chapter"><a href="https://www.youtube.com/watch?v={ep["id"]}&amp;t={ch["t"]}s" '
                f'target="_blank" rel="noopener"><span class="ep-chapters__time">{mmss(ch["t"])}</span>{e(ch["chapter"])}</a></h3>\n'
                f'          <div class="ep-transcript__lines">\n{lines}\n          </div>')
        body = ('        <details class="ep-transcript" data-reveal>\n'
                '          <summary data-i18n="ep_transcript_open">展開完整逐字稿</summary>\n'
                + "\n".join(parts) + "\n        </details>")
        blocks.append(section("transcript", "TRANSCRIPT", "ep_transcript", "完整逐字稿", body, alt))
        alt = not alt

    nav = []
    if prev_ep:
        nav.append(f'<a class="ep-nav__link" href="{page_url(prev_ep)}"><span>上一集</span>{e(prev_ep["title"])}</a>')
    if next_ep:
        nav.append(f'<a class="ep-nav__link ep-nav__link--next" href="{page_url(next_ep)}"><span>下一集</span>{e(next_ep["title"])}</a>')
    nav_html = (f'\n        <nav class="ep-nav" aria-label="集數導覽">\n          '
                + "\n          ".join(nav) + "\n        </nav>") if nav else ""

    # 片名本身就長，節目名留在頁面與結構化資料裡，標題只加品牌，免得在搜尋結果被截斷
    return head(f"{title}｜欣晨工業", desc, url, ld,
                og_image=f"https://i.ytimg.com/vi/{ep['id']}/maxresdefault.jpg") + f"""
<body>
  <a href="#main-content" class="skip-link">跳到主要內容 / Skip to content</a>
  {header}
  <main id="main-content">

    <section class="page-banner" aria-labelledby="page-title">
      <div class="page-banner__bg" aria-hidden="true"></div>
      <div class="container ep-article">
        <div class="page-banner__content" data-reveal>
          <nav aria-label="麵包屑" class="breadcrumb">
            <ol class="breadcrumb__list" role="list">
              <li class="breadcrumb__item"><a href="index.html" data-i18n="nav_home">首頁</a></li>
              <li class="breadcrumb__item"><a href="videos.html" data-i18n="nav_videos">影片</a></li>
              <li class="breadcrumb__item" aria-current="page">EP.{ep['no']}</li>
            </ol>
          </nav>
          <p class="section-eyebrow">{e(db['show'])}　EP.{ep['no']}</p>
          <h1 class="page-banner__title ep-title" id="page-title">{e(title)}</h1>
          <p class="ep-meta"><time datetime="{ep['published']}">{ep['published']}</time>　·　{mmss(ep['seconds'])}　·　繁中／English 字幕</p>{f'''
          <p class="ep-problem"><span>本集解決</span>{e(ep['problem'])}</p>''' if ep.get('problem') else ''}
        </div>
      </div>
    </section>

    <section class="section prod-detail" id="watch" aria-label="影片">
      <div class="container ep-article">
        <div class="ep-embed">
          <!-- 先放縮圖，點了才載入 YouTube 播放器：嵌入本身約 1 MB 腳本並設第三方 Cookie，
               單集頁的載入時間大半花在這裡。Google 由 VideoObject 與影片 sitemap 認得這支影片。 -->
          <button class="ep-embed__facade" type="button" data-yt="{ep['id']}" data-title="{e(title)}"
                  aria-label="播放影片：{e(title)}">
            <img src="https://i.ytimg.com/vi/{ep['id']}/hqdefault.jpg"
                 srcset="https://i.ytimg.com/vi/{ep['id']}/hqdefault.jpg 480w, https://i.ytimg.com/vi/{ep['id']}/sddefault.jpg 640w, https://i.ytimg.com/vi/{ep['id']}/maxresdefault.jpg 1280w"
                 sizes="(max-width: 960px) 100vw, 920px" alt="" width="1280" height="720" fetchpriority="high">
            <span class="ep-embed__play" aria-hidden="true"></span>
          </button>
          <noscript><iframe src="https://www.youtube-nocookie.com/embed/{ep['id']}" title="{e(title)}"
                  loading="lazy" allow="accelerometer; encrypted-media; gyroscope; picture-in-picture"
                  allowfullscreen></iframe></noscript>
        </div>
        <p class="ep-intro">{e(ep.get('intro') or ep.get('summary') or '')}</p>
        <div class="ep-follow" data-reveal>
          <a href="{CHANNEL}?sub_confirmation=1" class="btn btn--accent" target="_blank" rel="noopener" data-i18n="ep_subscribe">訂閱 YouTube 頻道</a>
          <a href="{FB_PAGE}" class="btn btn--outline" target="_blank" rel="noopener" data-i18n="ep_follow_fb">追蹤 Facebook 粉專</a>
          <span class="ep-follow__note" data-i18n="ep_schedule">每 10 天更新一集（台灣時間上午 10:00）</span>
        </div>{nav_html}
      </div>
    </section>
{''.join(blocks)}

    <section class="cta-banner" aria-labelledby="cta-title">
      <div class="container">
        <div class="cta-banner__content" data-reveal>
          <p class="section-eyebrow">GET STARTED</p>
          <h2 class="cta-banner__title" id="cta-title">影片裡的作法，想用在您的產線上？</h2>
          <p class="cta-banner__desc">歡迎提供您的工件、節拍與現場條件，欣晨工業技術團隊將協助評估可行方案。</p>
          <a href="contact.html" class="btn btn--accent btn--xl" data-i18n="nav_contact">聯絡我們</a>
        </div>
      </div>
    </section>

  </main>
  {footer}
"""


# ── 首頁「最新一集」 ──────────────────────────────────────────────────────
def build_latest(db):
    if not db["episodes"]:
        return ""
    ep = db["episodes"][0]
    pts = (ep.get("key_points") or [])[:3]
    pts_html = ("\n" + "\n".join(f"              <li>{e(p)}</li>" for p in pts)) if pts else ""
    lead = e(ep.get("intro") or ep.get("summary") or "")
    if len(lead) > 140:
        lead = lead[:138] + "…"
    return f"""
    <section class="section latest-ep" id="latest-episode" aria-labelledby="latest-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow">FIRST PRINCIPLES OF SMART MFG</p>
          <h2 class="section-title" id="latest-title" data-i18n="ep_latest">最新一集</h2>
        </header>
        <div class="latest-ep__grid" data-reveal>
          <a class="latest-ep__thumb video-card__thumb" href="{page_url(ep)}" aria-label="{e(ep['title'])}">
            <img src="https://i.ytimg.com/vi/{ep['id']}/hqdefault.jpg" alt="" loading="lazy" width="480" height="360">
            <span class="video-card__play" aria-hidden="true">▶</span>
            <span class="video-card__dur">{mmss(ep['seconds'])}</span>
          </a>
          <div class="latest-ep__body">
            <p class="video-card__date">EP.{ep['no']}　{ep['published']}</p>
            <h3 class="latest-ep__title"><a href="{page_url(ep)}">{e(ep['title'])}</a></h3>
            <p class="latest-ep__lead">{lead}</p>
            {'<ul class="latest-ep__points" role="list">' + pts_html + '\n            </ul>' if pts else ''}
            <div class="latest-ep__actions">
              <a href="{page_url(ep)}" class="btn btn--accent" data-i18n="ep_read">閱讀重點與 SOP</a>
              <a href="videos.html" class="btn btn--outline" data-i18n="ep_all">全部集數</a>
            </div>
          </div>
        </div>
      </div>
    </section>
"""


def update_index(db):
    s = INDEX.read_text(encoding="utf-8")
    if MARK_START not in s:
        anchor = '    <section class="section marquee-wrap" id="partners"'
        if anchor not in s:
            print("   ⚠️  首頁找不到插入位置，略過最新一集區塊")
            return
        s = s.replace(anchor, f"    {MARK_START}\n    {MARK_END}\n\n{anchor}", 1)
    a = s.index(MARK_START) + len(MARK_START)
    b = s.index(MARK_END)
    s = s[:a] + build_latest(db) + "    " + s[b:]
    INDEX.write_bytes(s.replace("\r\n", "\n").encode("utf-8"))


VIDEO_NS = 'xmlns:video="http://www.google.com/schemas/sitemap-video/1.1"'


def update_sitemap(db):
    """各集文章頁寫入 sitemap，並附 Google 影片 sitemap 擴充欄位

    影片 sitemap 是 Google 官方用來發現影片的管道：縮圖、時長、
    發布日與播放器網址都直接給，不必等爬蟲自己從頁面推斷。
    每次整批重寫各集的區塊，舊格式的項目也會一併更新。
    """
    s = SITEMAP.read_text(encoding="utf-8")
    if VIDEO_NS not in s:
        s = s.replace("<urlset ", f"<urlset {VIDEO_NS}\n        ", 1)
    # 不吃結尾換行：相鄰兩個區塊若共用同一個換行，re.sub 會跳過下一個，
    # 每次重建就多留一份重複的項目（曾經發生過）
    s = re.sub(r"[ \t]*<url>\s*<loc>https://www\.hsinchan\.com/video-[^<]+</loc>.*?</url>[ \t]*\n?",
               "", s, flags=re.S)
    s = re.sub(r"\n{3,}", "\n\n", s)

    blocks = []
    for ep in db["episodes"]:
        desc = e((ep.get("intro") or ep.get("summary") or ep["title"])[:2000])
        blocks.append(f"""  <url>
    <loc>{BASE}{page_url(ep)}</loc>
    <lastmod>{ep['published']}</lastmod>
    <changefreq>monthly</changefreq>
    <priority>0.7</priority>
    <video:video>
      <video:thumbnail_loc>https://i.ytimg.com/vi/{ep['id']}/maxresdefault.jpg</video:thumbnail_loc>
      <video:title>{e(ep['title'])}</video:title>
      <video:description>{desc}</video:description>
      <video:player_loc>https://www.youtube.com/embed/{ep['id']}</video:player_loc>
      <video:duration>{int(ep['seconds'])}</video:duration>
      <video:publication_date>{ep['published']}T10:30:00+08:00</video:publication_date>
      <video:family_friendly>yes</video:family_friendly>
      <video:uploader info="{CHANNEL_PERMANENT}">欣晨工業有限公司</video:uploader>
    </video:video>
  </url>""")
    s = s.replace("</urlset>", "\n".join(blocks) + "\n</urlset>")
    SITEMAP.write_bytes(s.replace("\r\n", "\n").encode("utf-8"))
    print(f"   sitemap：{len(blocks)} 集含影片擴充欄位")


def update_feed(db):
    """Atom 訂閱源：Feedly 等閱讀器、Bing 與 LLM 爬蟲都會定期抓 feed 找新內容"""
    eps = db["episodes"][:30]
    updated = (eps[0].get("publish_at") or f"{eps[0]['published']}T10:00:00+08:00") if eps \
        else "2026-11-03T10:00:00+08:00"
    entries = []
    for ep in eps:
        when = ep.get("publish_at") or f"{ep['published']}T10:00:00+08:00"
        pts = "".join(f"<li>{e(p)}</li>" for p in ep.get("key_points") or [])
        content = (f"<p>{e(ep.get('intro') or ep.get('summary') or '')}</p>"
                   + (f"<ol>{pts}</ol>" if pts else "")
                   + f'<p><a href="https://www.youtube.com/watch?v={ep["id"]}">YouTube</a></p>')
        entries.append(f"""  <entry>
    <title>{e(ep['title'])}</title>
    <link href="{BASE}{page_url(ep)}"/>
    <id>{BASE}{page_url(ep)}</id>
    <published>{when}</published>
    <updated>{when}</updated>
    <summary>{e((ep.get('intro') or ep.get('summary') or ep['title'])[:300])}</summary>
    <content type="html">{e(content)}</content>
  </entry>""")
    feed = f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="zh-TW">
  <title>{e(db['show'])}｜欣晨工業</title>
  <subtitle>用第一性原理與五步演算法拆解智慧製造，每 10 天更新一集</subtitle>
  <link href="{BASE}videos.html"/>
  <link rel="self" href="{BASE}feed.xml"/>
  <id>{BASE}videos.html</id>
  <updated>{updated}</updated>
  <author><name>欣晨工業有限公司 Hsin-Chan Industrial</name><uri>{BASE}</uri></author>
{chr(10).join(entries)}
</feed>
"""
    write(FEED, feed)


def update_llms(db):
    """llms.txt / llms-full.txt 的集數清單，只改標記之間的內容

    llms.txt 列每集的標題、網址與重點；llms-full.txt 再加上 SOP 與效益。
    LLM 回答「怎麼導入智慧製造」這類問題時，引用得到的是具體作法，
    出處則指回欣晨的官網。
    """
    for path in LLMS:
        if not path.exists():
            continue
        full = path.name == "llms-full.txt"
        s = path.read_text(encoding="utf-8")
        if LLMS_START not in s:
            s = s.rstrip("\n") + (
                "\n\n## 11. 影片節目逐集內容 / Video Episodes\n\n" if full
                else "\n\n### 集數 / Episodes\n\n") + f"{LLMS_START}\n{LLMS_END}\n"
        out = []
        for ep in db["episodes"]:
            out.append(f"#### EP.{ep['no']}　{ep['title']}\n"
                       f"- 發布：{ep['published']}　片長：{mmss(ep['seconds'])}\n"
                       f"- 文章頁：{BASE}{page_url(ep)}\n"
                       f"- YouTube：https://www.youtube.com/watch?v={ep['id']}")
            if ep.get("key_points"):
                out.append("重點：\n" + "\n".join(f"- {p}" for p in ep["key_points"]))
            if full and ep.get("sop_steps"):
                out.append("導入 SOP（依質疑→刪除→簡化→加快→自動化排序）：\n"
                           + "\n".join(f"{i}. {x}" for i, x in enumerate(ep["sop_steps"], 1)))
            if full and ep.get("benefits"):
                out.append("執行效益：\n" + "\n".join(f"- {b}" for b in ep["benefits"]))
            out.append("")
        a = s.index(LLMS_START) + len(LLMS_START)
        b = s.index(LLMS_END)
        s = s[:a] + "\n" + "\n".join(out) + s[b:]
        write(path, s)


def write(path, text):
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-json", metavar="FILE")
    ap.add_argument("--add", metavar="YOUTUBE_ID")
    ap.add_argument("--title")
    ap.add_argument("--date", default=str(date.today()))
    ap.add_argument("--seconds", type=int, default=0)
    ap.add_argument("--summary", default="")
    args = ap.parse_args()

    db = load()
    if args.from_json:
        ep = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        if add_episode(db, ep):
            print(f"   已加入：{ep['title']}")
    elif args.add:
        if not args.title:
            raise SystemExit("--add 需要同時給 --title")
        if add_episode(db, {"id": args.add, "title": args.title, "published": args.date,
                            "seconds": args.seconds, "summary": args.summary}):
            print(f"   已加入：{args.title}")

    number_episodes(db)
    save(db)

    # 排程發布的集數在上線前不出現在官網：影片此時仍是私人狀態，
    # 嵌入只會顯示「無法播放」。週三的發布工作流程會再重建一次。
    hidden = [ep for ep in db["episodes"] if not is_live(ep)]
    for ep in hidden:
        print(f"   ⏳ 尚未上線，暫不顯示：{ep['title'][:24]}（{ep.get('publish_at')}）")
    db = dict(db, episodes=[ep for ep in db["episodes"] if is_live(ep)])

    header, footer = chrome()
    eps_old_first = sorted(db["episodes"], key=lambda x: x["published"])
    write(ROOT / "videos.html", build_index(db, header, footer))
    for i, ep in enumerate(eps_old_first):
        prev_ep = eps_old_first[i - 1] if i > 0 else None
        next_ep = eps_old_first[i + 1] if i + 1 < len(eps_old_first) else None
        write(ROOT / page_url(ep), build_episode(db, ep, header, footer, prev_ep, next_ep))
    update_index(db)
    update_sitemap(db)
    update_feed(db)
    update_llms(db)
    print(f"已重建：videos.html、{len(db['episodes'])} 個單集頁、首頁最新一集、sitemap、feed、llms")


if __name__ == "__main__":
    main()
