"""選型指南頁產生器：內容寫在各指南的 spec（中英日三語），這裡負責組出 HTML 與寫入 i18n.js

選型指南是 LLM 與搜尋引擎最常引用的頁型：直接回答買家的問題、附比較表、算式與常見問題。
版面沿用產品頁（head、導覽列、頁尾），JSON-LD 換成 TechArticle + FAQPage + BreadcrumbList。

用法：python scripts/guides/<指南>.py
產生後執行 python scripts/build_i18n_pages.py 重建英日文版（頁面要先加進該檔的 PAGES）。
"""
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BASE = "https://www.hsinchan.com/"
e = lambda s: html.escape(s, quote=False)


def build(spec):
    T = spec["T"]
    zh = lambda k: T[k][0]
    tag = lambda t, k, attrs="": f'<{t}{attrs} data-i18n="{k}">{e(zh(k))}</{t}>'

    def cell(t, x, attrs=""):
        # 翻譯鍵 → 帶 data-i18n；其他（型號、數字）原樣輸出
        return tag(t, x, attrs) if x in T else f"<{t}{attrs}>{e(x)}</{t}>"

    def table(label, head, rows):
        ths = "".join(cell("th", h, ' scope="col"') for h in head)
        body = "\n".join("              <tr>" + cell("th", r[0], ' scope="row"') + "".join(cell("td", c) for c in r[1:]) + "</tr>"
                         for r in rows)
        return f"""        <div class="prod-detail__table-wrap" data-reveal>
          <table class="prod-detail__table" aria-label="{e(label)}">
            <thead><tr>{ths}</tr></thead>
            <tbody>
{body}
            </tbody>
          </table>
        </div>"""

    def items(lst, numbered):
        li = "\n".join(
            f'            <li class="prod-detail__type-item"><strong>{f"{numbered}{i}　" if numbered else ""}'
            f'<span data-i18n="{q}">{e(zh(q))}</span></strong><p data-i18n="{d}">{e(zh(d))}</p></li>'
            for i, (q, d) in enumerate(lst, 1))
        return f'        <ul class="prod-detail__type-list" data-reveal>\n{li}\n        </ul>'

    secs = []
    for i, s in enumerate(spec["sections"]):
        alt = i % 2 == 1
        if s["kind"] == "table":
            body = table(zh(s["title"]), s["head"], s["rows"])
        else:
            body = items(s["items"], s.get("prefix", ""))
        if s.get("note"):
            body += f'\n        <p class="svc-section-lead guide-note" data-reveal data-i18n="{s["note"]}">{e(zh(s["note"]))}</p>'
        lead = (f'\n        <p class="svc-section-lead" data-reveal data-i18n="{s["lead"]}">{e(zh(s["lead"]))}</p>'
                if s.get("lead") else "")
        sid = s["id"]
        secs.append(f"""
    <section class="section prod-detail{' prod-detail--alt' if alt else ''}" id="{sid}" aria-labelledby="{sid}-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow" data-i18n="{s['eyebrow']}">{e(zh(s['eyebrow']))}</p>
          <h2 class="section-title" id="{sid}-title" data-i18n="{s['title']}">{e(zh(s['title']))}</h2>
        </header>{lead}
{body}
      </div>
    </section>
""")
    faq_alt = len(spec["sections"]) % 2 == 1
    faqs = "\n".join(f"""          <details class="faq-item" itemscope itemprop="mainEntity" itemtype="https://schema.org/Question">
            <summary class="faq-item__q" itemprop="name" data-i18n="{q}">{e(zh(q))}</summary>
            <div class="faq-item__a" itemscope itemprop="acceptedAnswer" itemtype="https://schema.org/Answer">
              <p itemprop="text" data-i18n="{a}">{e(zh(a))}</p>
            </div>
          </details>""" for q, a in spec["faqs"])
    related = "\n".join(f"""          <a href="{href}" class="prod-detail__related-card">
            <strong data-i18n="{tk}">{e(zh(tk))}</strong>
            <span data-i18n="{dk}">{e(zh(dk))}</span>
          </a>""" for href, tk, dk in spec["related"])
    h = spec["hero"]
    p_href, p_key, p_zh = spec["parent"]
    # 相關區塊的標題與「查看全部」卡片：產品指南用產品頁的鍵，服務指南用服務頁的鍵
    rel_eb, rel_eb_zh, rel_t, rel_t_zh = spec.get("related_head", ("pd_eyebrow_related", "RELATED PRODUCTS",
                                                                   "pd_related_title", "相關產品"))
    all_href, all_t, all_t_zh, all_d, all_d_zh = spec.get("all_card", ("products.html", "pd_viewall", "查看全部產品",
                                                                       "pd_viewall_desc", "六大高溫工業耗材"))
    main = f"""  <main id="main-content">

    <section class="page-banner" aria-labelledby="guide-title">
      <div class="page-banner__bg" aria-hidden="true"></div>
      <div class="container">
        <div class="page-banner__content" data-reveal>
          <nav aria-label="麵包屑" class="breadcrumb">
            <ol class="breadcrumb__list" role="list">
              <li class="breadcrumb__item"><a href="index.html" data-i18n="nav_home">首頁</a></li>
              <li class="breadcrumb__item"><a href="{p_href}" data-i18n="{p_key}">{e(p_zh)}</a></li>
              <li class="breadcrumb__item" aria-current="page" data-i18n="{h['crumb']}">{e(zh(h['crumb']))}</li>
            </ol>
          </nav>
          <p class="section-eyebrow" data-i18n="{h['eyebrow']}">{e(zh(h['eyebrow']))}</p>
          <h1 class="page-banner__title" id="guide-title" data-i18n="{h['title']}">{e(zh(h['title']))}</h1>
          <p class="page-banner__lead" data-i18n="{h['lead']}">{e(zh(h['lead']))}</p>
          <div class="page-banner__actions">
            <a href="contact.html" class="btn btn--accent" data-i18n="{h['ask']}">{e(zh(h['ask']))}</a>
            <a href="{h['btn2'][0]}" class="btn btn--outline" data-i18n="{h['btn2'][1]}">{e(zh(h['btn2'][1]))}</a>
          </div>
        </div>
      </div>
    </section>
{"".join(secs)}
    <section class="section prod-detail{' prod-detail--alt' if faq_alt else ''}" id="faq" aria-labelledby="faq-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow" data-i18n="pd_eyebrow_faq">FAQ</p>
          <h2 class="section-title" id="faq-title" data-i18n="pd_faq_title">常見問題</h2>
        </header>
        <div class="faq-list" itemscope itemtype="https://schema.org/FAQPage" data-reveal>
{faqs}
        </div>
      </div>
    </section>

    <section class="section prod-detail{'' if faq_alt else ' prod-detail--alt'}" id="related" aria-labelledby="related-title">
      <div class="container">
        <header class="section-header" data-reveal>
          <p class="section-eyebrow" data-i18n="{rel_eb}">{e(rel_eb_zh)}</p>
          <h2 class="section-title" id="related-title" data-i18n="{rel_t}">{e(rel_t_zh)}</h2>
        </header>
        <div class="prod-detail__related" data-reveal>
{related}
          <a href="{all_href}" class="prod-detail__related-card prod-detail__related-card--all">
            <strong data-i18n="{all_t}">{e(all_t_zh)}</strong>
            <span data-i18n="{all_d}">{e(all_d_zh)}</span>
          </a>
        </div>
      </div>
    </section>

    <section class="cta-banner" aria-labelledby="cta-title">
      <div class="cta-banner__bg" aria-hidden="true">
        <div class="cta-banner__grid-overlay"></div>
        <div class="cta-banner__glow"></div>
      </div>
      <div class="container">
        <div class="cta-banner__content" data-reveal>
          <p class="section-eyebrow u-accent-light" data-i18n="pd_eyebrow_quote">GET A QUOTE</p>
          <h2 class="cta-banner__title" id="cta-title" data-i18n="{spec['cta'][0]}">{e(zh(spec['cta'][0]))}</h2>
          <p class="cta-banner__desc" data-i18n="{spec['cta'][1]}">{e(zh(spec['cta'][1]))}</p>
          <a href="contact.html" class="btn btn--accent btn--xl" data-i18n="pd_quote_btn">立即詢價</a>
        </div>
      </div>
    </section>

  </main>"""

    # ── 以產品頁為範本：沿用 head 的共用部分、導覽列、頁尾 ──
    src = (ROOT / spec["template"]).read_text(encoding="utf-8")
    head_end = src.index("</head>")
    head = src[:head_end]
    url = BASE + spec["slug"]
    title, desc = spec["meta_title"], spec["meta_desc"]

    def setm(s, attr, name, val):
        return re.sub(rf'(<meta {attr}="{re.escape(name)}" content=")[^"]*(")',
                      lambda m: m.group(1) + html.escape(val) + m.group(2), s, count=1)

    head = re.sub(r"<title>.*?</title>", f"<title>{e(title)}</title>", head, flags=re.S)
    for a, n, v in (("name", "description", desc), ("property", "og:title", title), ("property", "og:description", desc),
                    ("property", "og:url", url), ("name", "twitter:title", title), ("name", "twitter:description", desc),
                    ("name", "keywords", spec["keywords"])):
        head = setm(head, a, n, v)
    head = head.replace(f'href="{BASE}{spec["template"]}"', f'href="{url}"')
    head = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{url}">', head)
    faq_ld = [{"@type": "Question", "name": zh(q), "acceptedAnswer": {"@type": "Answer", "text": zh(a)}}
              for q, a in spec["faqs"]]
    org = {"@type": "Organization", "name": "欣晨工業有限公司", "url": BASE}
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "TechArticle", "@id": url + "#article", "headline": zh(h["title"]), "description": zh(h["lead"]),
         "inLanguage": "zh-TW", "datePublished": spec["date"], "dateModified": spec["date"],
         "author": org, "publisher": {**org, "logo": {"@type": "ImageObject", "url": BASE + "Logo.jpg"}},
         "mainEntityOfPage": url, "about": [{"@id": BASE + (p if "#" in p else p + "#product")} for p in spec["about"]]},
        {"@type": "FAQPage", "@id": url + "#faq", "mainEntity": faq_ld},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "首頁", "item": BASE},
            {"@type": "ListItem", "position": 2, "name": p_zh, "item": BASE + p_href},
            {"@type": "ListItem", "position": 3, "name": zh(h["crumb"]), "item": url}]},
    ]}
    ld_txt = "\n".join("  " + l for l in json.dumps(ld, ensure_ascii=False, indent=2).split("\n"))
    head = re.sub(r'(<script type="application/ld\+json">)(.*?)(</script>)',
                  lambda m: m.group(1) + "\n" + ld_txt + "\n  " + m.group(3), head, count=1, flags=re.S)
    rest = src[head_end:]
    pre_main = rest[:rest.index("  <main")]
    post_main = rest[rest.index("</main>") + len("</main>"):]
    (ROOT / spec["slug"]).write_text(head + pre_main + main + post_main, encoding="utf-8", newline="\n")
    print("寫入", spec["slug"], "；head 內 JSON-LD 區塊數：", len(re.findall(r"application/ld\+json", head)))

    # ── i18n.js：每個語言區塊末尾加入新鍵（已存在則覆寫成新內容）──
    p = ROOT / "i18n.js"
    js = p.read_text(encoding="utf-8")
    sys.path.insert(0, str(ROOT / "scripts"))
    from translate_i18n import find_block, scan_entries

    def lit(s):
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"

    for idx, lang in ((0, "zh"), (2, "ja"), (1, "en")):
        a, b = find_block(js, lang)
        have = scan_entries(js, a, b)
        add = [f"    {k}: {lit(v[idx])}," for k, v in T.items() if k not in have]
        if add:
            at = js.rindex("\n", 0, b) + 1
            js = js[:at] + "\n".join(add) + "\n" + js[at:]
        print(f"  i18n {lang}：新增 {len(add)} 個鍵（已存在 {len(T) - len(add)}）")
    p.write_text(js, encoding="utf-8", newline="\n")


def _text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def guide_markdown(path):
    """把指南頁（中文版）轉成純文字：標題、導言、表格、條列、常見問題"""
    s = path.read_text(encoding="utf-8")
    main = s[s.index("<main"):s.index("</main>")]
    out = [f"### [{_text(re.search(r'<h1[^>]*>(.*?)</h1>', main, re.S).group(1))}]({BASE}{path.name})",
           _text(re.search(r'class="page-banner__lead"[^>]*>(.*?)</p>', main, re.S).group(1))]
    for sec in re.findall(r'<section class="section prod-detail[^"]*" id="(?!related)[^"]*".*?</section>', main, re.S):
        out.append("\n#### " + _text(re.search(r"<h2[^>]*>(.*?)</h2>", sec, re.S).group(1)))
        blocks = re.finditer(r'<p class="svc-section-lead".*?</p>|<table.*?</table>|<ul class="prod-detail__type-list".*?</ul>'
                             r'|<details.*?</details>', sec, re.S)
        for m in blocks:
            body = m.group(0)
            kind = "<p" if body.startswith("<p") else "<table" if body.startswith("<table") else \
                   "<ul" if body.startswith("<ul") else "<details"
            if kind == "<p":
                out.append(_text(body))
            elif kind == "<table":
                rows = [[_text(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S)]
                        for r in re.findall(r"<tr>(.*?)</tr>", body, re.S)]
                if rows:
                    out.append("| " + " | ".join(rows[0]) + " |\n|" + "---|" * len(rows[0]))
                    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
            elif kind.startswith("<ul"):
                for strong, p in re.findall(r"<strong>(.*?)</strong><p[^>]*>(.*?)</p>", body, re.S):
                    out.append(f"- {_text(strong)}：{_text(p)}")
            else:
                q = _text(re.search(r"<summary[^>]*>(.*?)</summary>", body, re.S).group(1))
                a = _text(re.search(r'itemprop="text"[^>]*>(.*)', body, re.S).group(1))
                out.append(f"- 問：{q}\n  答：{a}")
    out.append(f"- 英文版 {BASE}en/{path.name} ／日文版 {BASE}ja/{path.name}")
    return "\n".join(out)


def update_llms_full():
    """llms-full.txt 的「選型指南」段落：收錄全部 guide-*.html 的完整內容，放在網站架構一節之前"""
    p = ROOT / "llms-full.txt"
    s = p.read_text(encoding="utf-8")
    head = "## 選型與導入評估指南（完整內容）/ Selection & Evaluation Guides"
    body = head + "\n\n" + "\n\n".join(guide_markdown(g) for g in sorted(ROOT.glob("guide-*.html"))) + "\n\n---\n\n"
    old = next((h for h in (head, "## 選型指南（完整內容）/ Selection Guides") if h in s), None)
    if old:
        a = s.index(old)
        b = s.index("## 10.", a)
        s = s[:a] + body + s[b:]
    else:
        b = s.index("## 10.")
        s = s[:b] + body + s[b:]
    p.write_text(s, encoding="utf-8", newline="\n")
    print("llms-full.txt：選型指南", len(list(ROOT.glob("guide-*.html"))), "篇")


if __name__ == "__main__":
    update_llms_full()
