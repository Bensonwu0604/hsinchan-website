#!/usr/bin/env python3
"""由中文頁面與 main.js 的翻譯表，產生靜態的英文 /en/ 與日文 /ja/ 頁面

為什麼需要：網站的日文、英文原本只靠 main.js 在瀏覽器裡把文字換掉。
GPTBot、ClaudeBot、PerplexityBot 等 LLM 爬蟲不執行 JavaScript，抓
product-heater.html?lang=en 拿到的仍是中文——用英文或日文詢問 AI
「台灣碳化矽保護管廠商」時，欣晨根本沒有可被比對的頁面。
預先產生好靜態檔，每種語言都有自己的網址、標題、說明與 hreflang。

做法與 main.js 完全相同：把帶 data-i18n 的元素內容換成該語言的翻譯；
JSON-LD 裡與某條中文翻譯完全相同的字串也一併換掉。其餘位元組原樣保留。

用法：
  python build_i18n_pages.py            產生全部頁面並更新 sitemap、中文頁 hreflang、llms.txt
  python build_i18n_pages.py --report   另外列出各頁仍未翻譯的中文片段
"""

import argparse
import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://www.hsinchan.com/"
LANGS = {"en": {"html": "en", "og": "en_US", "hreflang": "en"},
         "ja": {"html": "ja", "og": "ja_JP", "hreflang": "ja"}}
SITE = {"en": "Hsin-Chan Industrial Co., Ltd.", "ja": "欣晨工業 Hsin-Chan Industrial"}
# <title> 後綴用短名：Google 搜尋結果標題約 60 個半形字寬就截斷
SITE_SHORT = {"en": "Hsin-Chan Industrial", "ja": "欣晨工業"}

# 影片頁由 build_videos_page.py 產生，內容（逐字稿）沒有翻譯，不在此列
PAGES = ["index.html", "about.html", "products.html", "services.html",
         "product-heater.html", "product-thermocouple.html", "product-integrated-barrel.html",
         "product-sic-tube.html", "product-refractory.html", "product-graphite-tube.html",
         "guide-thermocouple.html", "guide-heater.html", "guide-barrel.html",
         "guide-robot.html", "guide-aoi.html",
         "service-digital-twin.html", "service-robot-integration.html",
         "service-custom-automation.html", "service-machine-vision.html",
         "service-fixture-design.html", "service-smart-upgrade.html", "service-nano-bubble.html",
         "technology.html", "esg.html", "careers.html", "contact.html"]
# privacy.html 沒有翻譯：產生外文版只會是一份中文內容的重複頁，外文頁直接連回中文版

# 首頁的大標是兩段動畫文字，不是單一翻譯鍵，標題與說明直接寫
INDEX_META = {
    "en": ("Hsin-Chan Industrial | Industrial Heaters, SiC Tubes & Automation, Taiwan",
           "Taiwan manufacturer since 1996: industrial heaters, thermocouples, integrated barrels, "
           "SiC protection tubes, refractory materials and nano-bubble fluid modules, plus robot "
           "integration, AOI machine vision, digital twin and custom automation services."),
    "ja": ("欣晨工業｜工業用ヒーター・熱電対・SiC保護管・自動化（台湾）",
           "1996年創業の台湾メーカー。工業用ヒーター、熱電対、一体型バレル、SiC保護管、耐火材料、"
           "ナノバブル流体モジュールを製造し、ロボット統合、AOI画像検査、デジタルツイン、"
           "専用機設計などの自動化サービスを提供します。"),
}

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
        "source", "track", "wbr"}
CJK = re.compile(r"[㐀-鿿]")


# ── 翻譯表 ────────────────────────────────────────────────────────────────
def load_translations():
    """直接讀 i18n.js 的 translations 物件（沿用 translate_i18n.py 的掃描器）"""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from translate_i18n import find_block, scan_entries

    src = (ROOT / "i18n.js").read_text(encoding="utf-8")

    def unescape(lit):
        # scan_entries 的解碼遇到中文加跳脫字元會變亂碼，這裡從原始字面量自己解
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)),
                      lit[1:-1])

    out = {}
    for lang in ("zh", "ja", "en"):
        a, b = find_block(src, lang)
        out[lang] = {k: unescape(src[s:e]) for k, (_, s, e) in scan_entries(src, a, b).items()}
    return out


# ── HTML 改寫 ─────────────────────────────────────────────────────────────
class Rewriter(HTMLParser):
    """逐 token 原樣輸出，只換掉 data-i18n 元素的內容與需要改的屬性"""

    def __init__(self, table, attr_fn):
        super().__init__(convert_charrefs=False)
        self.t, self.attr_fn = table, attr_fn
        self.out, self.skip_depth = [], 0
        self.in_raw = None              # script / style
        self.untranslated = []

    def _emit_start(self, tag, attrs, raw, closed=False):
        raw = self.attr_fn(tag, dict(attrs), raw)
        self.out.append(raw)
        if closed or tag in VOID:
            return
        key = dict(attrs).get("data-i18n")
        if key and key in self.t:
            # 與 main.js 一樣是 textContent 取代：子元素一併被換掉
            self.out.append(html.escape(self.t[key], quote=False))
            self.skip_depth = 1

    def handle_starttag(self, tag, attrs):
        raw = self.get_starttag_text()
        if self.skip_depth:
            if tag not in VOID:
                self.skip_depth += 1
            return
        if tag in ("script", "style"):
            self.in_raw = tag
        self._emit_start(tag, attrs, raw)

    def handle_startendtag(self, tag, attrs):
        if self.skip_depth:
            return
        self._emit_start(tag, attrs, self.get_starttag_text(), closed=True)

    def handle_endtag(self, tag):
        if self.skip_depth:
            if tag in VOID:
                return
            self.skip_depth -= 1
            if self.skip_depth:
                return
        if tag == self.in_raw:
            self.in_raw = None
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_raw == "script" and self.attr_fn.ld is not None and "@context" in data:
            data = self.attr_fn.ld(data)
        elif not self.in_raw and CJK.search(data):
            self.untranslated.append(data.strip())
        self.out.append(data)

    def handle_entityref(self, name):
        if not self.skip_depth:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip_depth:
            self.out.append(f"&#{name};")

    def handle_comment(self, data):
        if not self.skip_depth:
            self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        self.out.append(f"<!{decl}>")

    def handle_pi(self, data):
        self.out.append(f"<?{data}>")

    def unknown_decl(self, data):
        self.out.append(f"<![{data}]>")


def page_url(lang, page):
    if lang == "zh":
        return BASE if page == "index.html" else BASE + page
    # vercel.json 設 trailingSlash: false，/en/ 會被 308 轉到 /en，標準網址用不帶斜線的
    return f"{BASE}{lang}" if page == "index.html" else f"{BASE}{lang}/{page}"


def hreflang_block(page, indent="  "):
    rows = [("zh-TW", page_url("zh", page)), ("en", page_url("en", page)),
            ("ja", page_url("ja", page)), ("x-default", page_url("zh", page))]
    return "\n".join(f'{indent}<link rel="alternate" hreflang="{h}" href="{u}">' for h, u in rows)


HREFLANG_RE = re.compile(r'(?:[ \t]*<link rel="alternate" hreflang="[^"]+" href="[^"]*">\n?)+')


def localize_link(value, lang):
    """外文頁的相對連結一律改成絕對路徑

    翻譯過的頁面指向同語言版本，其他資源與頁面指回根目錄。不能保留相對路徑：
    首頁的網址是 /en（不帶斜線），相對連結會解析到根目錄的中文頁。
    """
    v = value.strip()
    if not v or re.match(r"^([a-z][a-z0-9+.-]*:|/|#)", v, re.I):
        return value
    name, rest = re.match(r"([^?#]*)(.*)", v).groups()
    if name in PAGES:
        return (f"/{lang}" if name == "index.html" else f"/{lang}/{name}") + rest
    return "/" + v


# 地址、品牌與正式名稱照原樣保留：翻譯了反而對不上真實的登記資料
KEEP_KEYS = {"streetAddress", "addressLocality", "addressRegion", "postalCode",
             "alternateName", "legalName", "brand", "@id", "url", "sameAs"}


def _norm(t):
    return re.sub(r"[\s，。、；：！？,.;:!?（）()「」『』\"'“”‘’・·—\-|｜/]", "", t)


_FUZZY_CACHE = {}


def make_fuzzy(lang, T):
    """中文字串 → 翻譯：先正規化比對，再用相似度（≥0.85）找最接近的一條"""
    import difflib
    zh = {k: v for k, v in T["zh"].items() if k in T[lang] and CJK.search(v)}
    by_norm = {_norm(v): k for k, v in zh.items()}
    norms = list(by_norm)

    def fuzzy(v):
        ck = (lang, v)
        if ck in _FUZZY_CACHE:
            return _FUZZY_CACHE[ck]
        n = _norm(v)
        key = by_norm.get(n)
        if not key and len(n) >= 8:
            m = difflib.get_close_matches(n, norms, n=1, cutoff=0.85)
            key = by_norm[m[0]] if m else None
        _FUZZY_CACHE[ck] = T[lang][key] if key else None
        return _FUZZY_CACHE[ck]
    return fuzzy


def make_attr_fn(lang, zh2x, fuzzy=lambda v: None):
    lang_attrs = ("href", "src", "poster", "action", "data-src")

    def fn(tag, attrs, raw):
        for a in lang_attrs:
            if a in attrs and attrs[a] is not None:
                new = localize_link(attrs[a], lang)
                if new != attrs[a]:
                    raw = raw.replace(f'{a}="{attrs[a]}"', f'{a}="{html.escape(new)}"', 1)
        if attrs.get("srcset"):
            new = ", ".join(localize_link(p.strip().split(" ")[0], lang) +
                            ("" if len(p.strip().split(" ")) == 1 else " " + p.strip().split(" ", 1)[1])
                            for p in attrs["srcset"].split(","))
            raw = raw.replace(f'srcset="{attrs["srcset"]}"', f'srcset="{new}"', 1)
        ph = attrs.get("data-i18n-ph")
        if ph and ph in fn.table and "placeholder" in attrs:
            raw = raw.replace(f'placeholder="{attrs["placeholder"]}"',
                              f'placeholder="{html.escape(fn.table[ph])}"', 1)
        for a in ("aria-label", "title", "alt"):
            if attrs.get(a) and attrs[a] in zh2x:
                raw = raw.replace(f'{a}="{attrs[a]}"', f'{a}="{html.escape(zh2x[attrs[a]])}"', 1)
        return raw

    def ld(text):
        """把 JSON-LD 裡的中文換成目標語言

        結構化資料與頁面可見內容必須同語言，否則英文頁上掛著中文的 FAQ。
        先找完全相同的中文翻譯；JSON-LD 常是同一句話的略寫或標點不同，
        再用正規化後比對與相似度比對；仍找不到時，產品／服務／網頁節點的
        名稱與說明改用本頁已翻譯的標題與導言。地址、品牌名照原樣保留。
        """
        try:
            obj = json.loads(text)
        except ValueError:
            return text

        def tr(v):
            if not CJK.search(v):
                return v
            if v in zh2x:
                return zh2x[v]
            return fuzzy(v) or v

        def walk(x, key=None):
            if isinstance(x, dict):
                node = {k: ("en" if lang == "en" else "ja") if k == "inLanguage"
                        else x[k] if k in KEEP_KEYS else walk(v, k) for k, v in x.items()}
                types = node.get("@type")
                types = types if isinstance(types, list) else [types]
                if set(types) & {"Product", "Service", "WebPage", "AboutPage", "ContactPage",
                                 "CollectionPage", "ItemPage"} and                         str(node.get("@id", "")).split("#")[0] == fn.page_zh_url:
                    if isinstance(node.get("description"), str) and CJK.search(node["description"]):
                        node["description"] = fn.page_desc
                    if isinstance(node.get("name"), str) and CJK.search(node["name"]):
                        node["name"] = fn.page_title
                # 目錄項目（首頁的產品服務總覽、ESG 清單）指向其他頁：用那一頁的翻譯
                target = str(node.get("url") or node.get("@id") or "").split("#")[0]
                if target in fn.linked:
                    h1, _, ldesc = fn.linked[target]
                    if isinstance(node.get("description"), str) and CJK.search(node["description"]):
                        node["description"] = ldesc
                    if isinstance(node.get("name"), str) and CJK.search(node["name"]):
                        node["name"] = h1
                return node
            if isinstance(x, list):
                return [walk(v, key) for v in x]
            if isinstance(x, str):
                return tr(x)
            return x

        indent = re.match(r"\s*", text).group(0)
        body = json.dumps(walk(obj), ensure_ascii=False, indent=2)
        return "\n" + "\n".join("  " + l for l in body.split("\n")) + "\n  "

    fn.ld = ld
    return fn


def first_text(page_html, table, cls):
    m = re.search(rf'class="[^"]*\b{cls}\b[^"]*"[^>]*data-i18n="([^"]+)"', page_html)
    return table.get(m.group(1)) if m else None


def set_meta(s, attr, name, value):
    v = html.escape(value)
    return re.sub(rf'(<meta {attr}="{re.escape(name)}" content=")[^"]*(")',
                  lambda m: m.group(1) + v + m.group(2), s, count=1)


_META = {}


def page_meta(page, lang, T):
    """(頁面大標, <title>, 說明)；JSON-LD 指向此頁的項目也用這組文字"""
    if (page, lang) in _META:
        return _META[page, lang]
    src = (ROOT / page).read_text(encoding="utf-8")
    table = T[lang]
    if page == "index.html":
        h1 = SITE[lang]
        title, desc = INDEX_META[lang]
    else:
        h1 = first_text(src, table, "page-banner__title") or first_text(src, table, "hero__title")
        lead = first_text(src, table, "page-banner__lead") or first_text(src, table, "hero__subtitle")
        sep = " | " if lang == "en" else "｜"
        title = f"{h1}{sep}{SITE_SHORT[lang]}" if h1 else SITE[lang]
        desc = lead or INDEX_META[lang][1]
    desc = re.sub(r"\s+", " ", desc).strip()
    if len(desc) > 300:
        desc = desc[:297] + "…"
    _META[page, lang] = (h1 or SITE[lang], title, desc)
    return _META[page, lang]


def build_page(page, lang, T, zh2x, report):
    src = (ROOT / page).read_text(encoding="utf-8")
    table = T[lang]
    _, title, desc = page_meta(page, lang, T)

    fn = make_attr_fn(lang, zh2x, make_fuzzy(lang, T))
    fn.table, fn.page_title, fn.page_desc = table, title, desc
    fn.page_zh_url = page_url("zh", page)
    fn.linked = {page_url("zh", p): page_meta(p, lang, T) for p in PAGES if p != page}
    rw = Rewriter(table, fn)
    rw.feed(src)
    rw.close()
    s = "".join(rw.out)

    url = page_url(lang, page)
    s = re.sub(r'<html lang="[^"]*"', f'<html lang="{LANGS[lang]["html"]}"', s, count=1)
    s = re.sub(r"<title>.*?</title>", lambda m: f"<title>{html.escape(title, quote=False)}</title>",
               s, count=1, flags=re.S)
    s = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{url}">', s, count=1)
    s = re.sub(r'[ \t]*<meta name="keywords" content="[^"]*">\n?', "", s, count=1)
    for attr, name, value in (("name", "description", desc), ("property", "og:title", title),
                              ("property", "og:description", desc), ("property", "og:url", url),
                              ("property", "og:locale", LANGS[lang]["og"]),
                              ("property", "og:site_name", SITE[lang]),
                              ("name", "twitter:title", title), ("name", "twitter:description", desc),
                              ("name", "apple-mobile-web-app-title", SITE[lang])):
        s = set_meta(s, attr, name, value)
    if HREFLANG_RE.search(s):
        s = HREFLANG_RE.sub(lambda m: hreflang_block(page) + "\n", s, count=1)
    else:
        s = s.replace("</head>", hreflang_block(page) + "\n</head>", 1)

    out = ROOT / lang / page
    out.parent.mkdir(exist_ok=True)
    out.write_bytes(s.replace("\r\n", "\n").encode("utf-8"))

    seen = [u for u in dict.fromkeys(rw.untranslated) if u]
    if report and seen:
        print(f"   {lang}/{page}：{len(seen)} 段未翻譯，例：{' / '.join(x[:24] for x in seen[:3])}")
    return len(seen)


# ── 中文頁、sitemap、llms.txt ──────────────────────────────────────────────
def update_zh_hreflang():
    for page in PAGES:
        p = ROOT / page
        s = p.read_text(encoding="utf-8")
        new = HREFLANG_RE.sub(lambda m: hreflang_block(page) + "\n", s, count=1) \
            if HREFLANG_RE.search(s) else s.replace("</head>", hreflang_block(page) + "\n</head>", 1)
        if new != s:
            p.write_bytes(new.encode("utf-8"))


I18N_START, I18N_END = "<!-- I18N-PAGES:START -->", "<!-- I18N-PAGES:END -->"


def update_sitemap():
    p = ROOT / "sitemap.xml"
    s = p.read_text(encoding="utf-8")
    # 既有中文頁的 ?lang= 替代網址改為靜態網址
    for page in PAGES:
        for lang in LANGS:
            old = (f"{BASE}?lang={lang}" if page == "index.html" else f"{BASE}{page}?lang={lang}")
            s = s.replace(f'href="{old}"', f'href="{page_url(lang, page)}"')
    blocks = []
    for lang in LANGS:
        for page in PAGES:
            alts = "\n".join(
                f'    <xhtml:link rel="alternate" hreflang="{h}" href="{u}"/>'
                for h, u in (("zh-TW", page_url("zh", page)), ("en", page_url("en", page)),
                             ("ja", page_url("ja", page)), ("x-default", page_url("zh", page))))
            pri = "0.9" if page.startswith(("product", "service")) or page == "index.html" else "0.6"
            blocks.append(f"  <url>\n    <loc>{page_url(lang, page)}</loc>\n"
                          f"    <changefreq>monthly</changefreq>\n    <priority>{pri}</priority>\n{alts}\n  </url>")
    body = f"  {I18N_START}\n" + "\n".join(blocks) + f"\n  {I18N_END}\n"
    if I18N_START in s:
        s = re.sub(rf"  {re.escape(I18N_START)}.*?{re.escape(I18N_END)}\n", lambda m: body, s, flags=re.S)
    else:
        s = s.replace("</urlset>", body + "</urlset>")
    p.write_bytes(s.encode("utf-8"))


LLMS_START, LLMS_END = "<!-- I18N-PAGES:START -->", "<!-- I18N-PAGES:END -->"


def update_llms(T):
    """llms.txt 列出英文、日文版的產品與服務頁，附該語言的名稱與一句說明"""
    p = ROOT / "llms.txt"
    s = p.read_text(encoding="utf-8")
    lines = []
    for lang, head in (("en", "### English pages"), ("ja", "### 日本語ページ")):
        lines.append(head)
        for page in PAGES:
            if not page.startswith(("product-", "service-")) and page not in ("products.html", "services.html"):
                continue
            src = (ROOT / page).read_text(encoding="utf-8")
            name = first_text(src, T[lang], "page-banner__title") or page
            lead = first_text(src, T[lang], "page-banner__lead") or ""
            lead = re.sub(r"\s+", " ", lead).strip()
            lines.append(f"- [{name}]({page_url(lang, page)})" + (f": {lead}" if lead else ""))
        lines.append("")
    block = (f"{LLMS_START}\n## 英文與日文版 / English & Japanese Versions\n\n"
             "Every product and service page is also published as static English and Japanese HTML.\n\n"
             + "\n".join(lines) + f"{LLMS_END}\n")
    if LLMS_START in s:
        s = re.sub(rf"{re.escape(LLMS_START)}.*?{re.escape(LLMS_END)}\n", lambda m: block, s, flags=re.S)
    else:
        anchor = "## 核心實體資訊 / Core Entity"
        s = s.replace(anchor, block + "\n" + anchor, 1) if anchor in s else s + "\n" + block
    p.write_bytes(s.encode("utf-8"))


ASSET_RE = re.compile(r'((?:href|src)=")(/?)(style\.css|main\.js)(?:\?v=[0-9a-f]+)?(")')


def stamp_assets():
    """style.css、main.js 的引用加上內容雜湊 ?v=

    vercel.json 讓 css/js 快取一年（immutable）。檔名不變時，回訪的人會一直
    拿到舊版——手機選單修好了，他們看到的還是壞的。網址帶內容雜湊，
    檔案一改網址就變，長快取與即時更新兩者兼得。
    """
    import hashlib

    def sha(name):
        return hashlib.sha1((ROOT / name).read_bytes()).hexdigest()[:10]

    # main.js 裡引用 i18n.js 的版本先填好，main.js 自己的雜湊才會反映這個變動
    js = (ROOT / "main.js").read_text(encoding="utf-8")
    js2 = re.sub(r"'/i18n\.js\?v=[0-9a-f]+'", f"'/i18n.js?v={sha('i18n.js')}'", js)
    if js2 != js:
        (ROOT / "main.js").write_bytes(js2.encode("utf-8"))
    ver = {name: sha(name) for name in ("style.css", "main.js")}
    for f in [*ROOT.glob("*.html"), *ROOT.glob("en/*.html"), *ROOT.glob("ja/*.html")]:
        s = f.read_text(encoding="utf-8")
        new = ASSET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}?v={ver[m.group(3)]}{m.group(4)}", s)
        if new != s:
            f.write_bytes(new.encode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    T = load_translations()
    total = 0
    extra = json.loads((Path(__file__).resolve().parent / "i18n_ld_extra.json").read_text(encoding="utf-8"))
    content = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))
    for lang in LANGS:
        zh2x = {T["zh"][k]: v for k, v in T[lang].items() if k in T["zh"] and T["zh"][k] != v}
        # 首頁 FAQ 來自 content.json，英日文版以 id 對應
        other = {x["id"]: x for x in content.get(f"faq_{lang}", [])}
        for x in content.get("faq", []):
            if x["id"] in other:
                zh2x[x["question"]] = other[x["id"]]["question"]
                zh2x[x["answer"]] = other[x["id"]]["answer"]
        zh2x.update({k: v[lang] for k, v in extra.items() if isinstance(v, dict) and lang in v})
        for page in PAGES:
            total += build_page(page, lang, T, zh2x, args.report)
    update_zh_hreflang()
    update_sitemap()
    update_llms(T)
    stamp_assets()
    print(f"已產生 {len(PAGES) * len(LANGS)} 頁（en/、ja/），未翻譯片段合計 {total} 段")


if __name__ == "__main__":
    main()
