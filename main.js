/**
 * 欣晨工業有限公司 — Hsin-Chan Industrial Co., Ltd.
 * main.js · v1.1 · 2026-03-01  (optimized)
 *
 * Modules:
 *  1. i18n          — Language switcher (zh-TW / ja / en)
 *  2. nav           — Sticky header + mobile menu
 *  3. scrollReveal  — IntersectionObserver fade-in
 *  4. counter       — Animated number counting
 *  5. heroCanvas    — Particle network animation
 *  6. productTilt   — Mouse-parallax tilt on product images
 *  7. smoothScroll  — Smooth anchor link scrolling
 *  8. footerYear    — Auto-update copyright year
 */

'use strict';

/* 非阻塞字型：<head> 以 media="print" 載入 Google Fonts，頁面不必等它就能先畫出來；
   這裡切回 all 套用。CSP 不允許行內 onload，所以放在這裡，而且要在最前面執行。 */
document.querySelectorAll('link[data-async-css]').forEach(link => { link.media = 'all'; });


/* ═══════════════════════════════════════════════════════════════════════════
   2. i18n LANGUAGE SWITCHER
   ═══════════════════════════════════════════════════════════════════════════ */
const i18n = (() => {
  const STORAGE_KEY = 'xinchen-lang';
  const DEFAULT     = 'zh';
  const SUPPORTED   = ['zh', 'ja', 'en'];
  const LANG_ATTR   = { zh: 'zh-TW', ja: 'ja', en: 'en' };

  let current = DEFAULT;

  // 頁面本身的語言：中文頁是 zh-TW，/en、/ja 靜態頁是 en、ja，HTML 裡的字已經是這個語言。
  // 用 <html lang> 判斷而不是網址：外文首頁的網址是 /en（不帶斜線）。
  const PAGE_LANG = { 'zh-TW': 'zh', ja: 'ja', en: 'en' }[document.documentElement.lang] || DEFAULT;

  // 翻譯表（i18n.js，約 120 KB）只在需要就地換字時才載入。
  // 版本號由 scripts/build_i18n_pages.py 依檔案內容填入。
  const I18N_SRC = '/i18n.js?v=b74204853b';
  let swapped = false;     // 畫面文字是否已被換成別的語言
  let loading = null;

  function loadTable() {
    if (typeof translations !== 'undefined') return Promise.resolve();
    if (!loading) {
      loading = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = I18N_SRC;
        script.onload = resolve;
        script.onerror = reject;
        document.head.appendChild(script);
      });
    }
    return loading;
  }

  function setTexts(lang) {
    document.querySelectorAll('[data-i18n]').forEach(el => {
      const text = translations[lang][el.getAttribute('data-i18n')];
      if (text !== undefined) el.textContent = text;
    });
    document.querySelectorAll('[data-i18n-ph]').forEach(el => {
      const text = translations[lang][el.getAttribute('data-i18n-ph')];
      if (text !== undefined) el.placeholder = text;
    });
  }

  function apply(lang) {
    if (!SUPPORTED.includes(lang)) lang = DEFAULT;
    current = lang;

    document.documentElement.lang = LANG_ATTR[lang];

    // Sync ALL lang-btn groups (header + footer)
    document.querySelectorAll('.lang-btn').forEach(btn => {
      const active = btn.getAttribute('data-lang') === lang;
      btn.classList.toggle('lang-btn--active', active);
      btn.setAttribute('aria-pressed', String(active));
    });

    try { localStorage.setItem(STORAGE_KEY, lang); } catch (_) {}

    // Re-render FAQ in new language (contentApi may not be defined yet on first call)
    if (typeof contentApi !== 'undefined') contentApi.refresh();

    // 頁面原本就是這個語言、文字也沒被換過，就不必載入翻譯表（絕大多數瀏覽都是這種情況）
    if (lang === PAGE_LANG && !swapped) return;
    loadTable()
      .then(() => { setTexts(lang); swapped = lang !== PAGE_LANG; })
      .catch(() => {});
  }

  function saved() {
    try {
      const v = localStorage.getItem(STORAGE_KEY);
      return SUPPORTED.includes(v) ? v : DEFAULT;
    } catch (_) { return DEFAULT; }
  }

  // 有靜態版本的頁面切換語言時直接換網址：每種語言都有自己的網址，
  // 分享出去的連結與搜尋引擎看到的內容一致。沒有靜態版本的頁面維持就地切換。
  function staticUrl(lang) {
    const alt = document.querySelector(`link[rel="alternate"][hreflang="${LANG_ATTR[lang]}"]`);
    if (!alt || alt.getAttribute('href').includes('?lang=')) return null;
    const url = new URL(alt.getAttribute('href'), window.location.href);
    // 本機預覽或預覽網域時留在同一個站台
    return url.pathname + window.location.hash;
  }

  function init() {
    document.querySelectorAll('.lang-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const lang = btn.getAttribute('data-lang');
        const target = staticUrl(lang);
        const here = window.location.pathname + window.location.hash;
        if (target && target !== here && window.location.protocol !== 'file:') {
          try { localStorage.setItem(STORAGE_KEY, lang); } catch (_) {}
          window.location.href = target;
          return;
        }
        apply(lang);
      });
    });
    // 外文靜態頁一律照頁面語言；中文頁才看網址參數與上次的選擇
    const urlLang = new URLSearchParams(window.location.search).get('lang');
    apply(PAGE_LANG !== DEFAULT ? PAGE_LANG
      : (SUPPORTED.includes(urlLang) ? urlLang : saved()));
  }

  return { init, apply, current: () => current };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   3. NAV — Sticky header + mobile menu
   ═══════════════════════════════════════════════════════════════════════════ */
const nav = (() => {
  const header = document.getElementById('site-header');
  const toggle = document.getElementById('navToggle');
  const menu   = document.getElementById('navMenu');

  let isOpen = false;
  const THRESHOLD = 60;

  const updateScroll = () => {
    const y = window.scrollY;
    header.classList.toggle('is-scrolled', y > THRESHOLD);
  };

  function open() {
    isOpen = true;
    menu.classList.add('is-open');
    toggle.setAttribute('aria-expanded', 'true');
    toggle.setAttribute('aria-label', '關閉選單');
    document.body.style.overflow = 'hidden';
  }

  function close() {
    isOpen = false;
    menu.classList.remove('is-open');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-label', '開啟選單');
    document.body.style.overflow = '';
  }

  function init() {
    if (!header || !toggle || !menu) return;

    window.addEventListener('scroll', updateScroll, { passive: true });
    updateScroll();

    toggle.addEventListener('click', () => isOpen ? close() : open());

    menu.querySelectorAll('.nav__link').forEach(l => l.addEventListener('click', close));

    document.addEventListener('click', e => {
      if (isOpen && !header.contains(e.target)) close();
    });

    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && isOpen) { close(); toggle.focus(); }
    });

    window.matchMedia('(min-width: 1367px)').addEventListener('change', e => {
      if (e.matches && isOpen) close();
    });
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   4. SCROLL REVEAL — IntersectionObserver
   ═══════════════════════════════════════════════════════════════════════════ */
const scrollReveal = (() => {
  function init() {
    const els = document.querySelectorAll('[data-reveal]');
    if (!els.length) return;

    // Apply stagger delays from data-reveal-delay attribute
    els.forEach(el => {
      const delay = el.getAttribute('data-reveal-delay');
      if (delay) el.style.transitionDelay = `${delay}ms`;
    });

    const observer = new IntersectionObserver(
      entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          observer.unobserve(entry.target);
        });
      },
      { rootMargin: '0px 0px -50px 0px', threshold: 0.1 }
    );

    els.forEach(el => observer.observe(el));
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   5. COUNTER — Animated number increment with easing
   ═══════════════════════════════════════════════════════════════════════════ */
const counter = (() => {
  // easeOutExpo for crisp deceleration
  function ease(t) { return t === 1 ? 1 : 1 - Math.pow(2, -10 * t); }

  function animate(el, target, suffix, duration) {
    const start = performance.now();
    const run = now => {
      // rAF 的時間戳是這一格的起點，可能早於 start；不夾住的話 p 會是負的，
      // easeOutExpo 把負值放大成 -8634401141264645000 這種數字
      const p = Math.max(0, Math.min((now - start) / duration, 1));
      el.textContent = Math.round(ease(p) * target) + suffix;
      if (p < 1) requestAnimationFrame(run);
      else {
        el.textContent = target + suffix;
        el.classList.add('stat-card__num--done');
        el.addEventListener('animationend', () => el.classList.remove('stat-card__num--done'), { once: true });
      }
    };
    requestAnimationFrame(run);
  }

  function init() {
    const els = document.querySelectorAll('[data-count]');
    if (!els.length) return;

    const observer = new IntersectionObserver(
      entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          const el     = entry.target;
          const target = parseInt(el.getAttribute('data-count'), 10);
          const suffix = el.getAttribute('data-suffix') || '';
          animate(el, target, suffix, 1600);
          observer.unobserve(el);
        });
      },
      { threshold: 0.5 }
    );

    els.forEach(el => observer.observe(el));
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   6. HERO CANVAS — Particle network with performance safeguards
   ═══════════════════════════════════════════════════════════════════════════ */
const heroCanvas = (() => {
  function init() {
    const canvas = document.getElementById('heroCanvas');
    if (!canvas) return;

    // Skip animation if user prefers reduced motion
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      canvas.style.display = 'none';
      return;
    }

    const ctx = canvas.getContext('2d');
    let W, H, particles, animId;
    const w = window.innerWidth;
    const N = w < 640 ? 20 : w < 1024 ? 40 : w < 1920 ? 60 : 80;
    const DIST = 130;

    class Particle {
      reset() {
        this.x  = Math.random() * W;
        this.y  = Math.random() * H;
        this.vx = (Math.random() - 0.5) * 0.3;
        this.vy = (Math.random() - 0.5) * 0.3;
        this.r  = Math.random() * 1.4 + 0.4;
        this.a  = Math.random() * 0.35 + 0.08;
      }
      constructor() { this.reset(); }
      update() {
        this.x += this.vx; this.y += this.vy;
        if (this.x < -20) this.x = W + 20;
        if (this.x > W + 20) this.x = -20;
        if (this.y < -20) this.y = H + 20;
        if (this.y > H + 20) this.y = -20;
      }
      draw() {
        ctx.beginPath();
        ctx.arc(this.x, this.y, this.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(43,75,107,${this.a})`;
        ctx.fill();
      }
    }

    function resize() {
      // Use offsetWidth/Height after layout
      W = canvas.width  = canvas.offsetWidth  || canvas.parentElement.offsetWidth;
      H = canvas.height = canvas.offsetHeight || canvas.parentElement.offsetHeight;
    }

    function build() {
      particles = Array.from({ length: N }, () => new Particle());
    }

    function connections() {
      for (let i = 0; i < particles.length; i++) {
        for (let j = i + 1; j < particles.length; j++) {
          const dx = particles[i].x - particles[j].x;
          const dy = particles[i].y - particles[j].y;
          const d  = Math.sqrt(dx * dx + dy * dy);
          if (d < DIST) {
            ctx.beginPath();
            ctx.moveTo(particles[i].x, particles[i].y);
            ctx.lineTo(particles[j].x, particles[j].y);
            ctx.strokeStyle = `rgba(43,75,107,${(1 - d / DIST) * 0.1})`;
            ctx.lineWidth = 0.7;
            ctx.stroke();
          }
        }
      }
    }

    function loop() {
      ctx.clearRect(0, 0, W, H);
      particles.forEach(p => { p.update(); p.draw(); });
      connections();
      animId = requestAnimationFrame(loop);
    }

    // Pause when tab is hidden to save CPU
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) cancelAnimationFrame(animId);
      else if (!heroHidden) loop();
    });

    // Pause when hero section is scrolled out of view
    let heroHidden = false;
    const heroSection = canvas.closest('#hero') || canvas.closest('section');
    if (heroSection) {
      const heroIO = new IntersectionObserver(entries => {
        heroHidden = !entries[0].isIntersecting;
        if (heroHidden) cancelAnimationFrame(animId);
        else if (!document.hidden) loop();
      }, { threshold: 0 });
      heroIO.observe(heroSection);
    }

    const ro = new ResizeObserver(() => { resize(); build(); });
    ro.observe(canvas.parentElement);

    // Defer init one frame so layout is complete
    requestAnimationFrame(() => {
      resize();
      build();
      loop();
    });
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   7. PRODUCT TILT — Mouse parallax on product highlight images
   ═══════════════════════════════════════════════════════════════════════════ */
const productTilt = (() => {
  const MAX_TILT = 6; // degrees

  function applyTilt(el) {
    el.addEventListener('mousemove', e => {
      const rect   = el.getBoundingClientRect();
      const x      = (e.clientX - rect.left) / rect.width  - 0.5;
      const y      = (e.clientY - rect.top)  / rect.height - 0.5;
      const rotX   = -y * MAX_TILT;
      const rotY   =  x * MAX_TILT;
      el.style.transform = `perspective(600px) rotateX(${rotX}deg) rotateY(${rotY}deg) scale(1.015)`;
    });

    el.addEventListener('mouseleave', () => {
      el.style.transform = '';
      el.style.transition = 'transform 0.6s cubic-bezier(0.25, 0.46, 0.45, 0.94)';
      setTimeout(() => { el.style.transition = ''; }, 650);
    });
  }

  function init() {
    // Skip on touch devices (tilt is meaningless without mouse)
    if (window.matchMedia('(hover: none)').matches) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    document.querySelectorAll('.product-hl__img').forEach(applyTilt);
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   8. SMOOTH SCROLL — Anchor links with offset for fixed header
   ═══════════════════════════════════════════════════════════════════════════ */
const smoothScroll = (() => {
  function init() {
    document.querySelectorAll('a[href^="#"]').forEach(link => {
      link.addEventListener('click', e => {
        const id     = link.getAttribute('href').slice(1);
        const target = document.getElementById(id);
        if (!target) return;

        e.preventDefault();

        const navH   = parseInt(
          getComputedStyle(document.documentElement).getPropertyValue('--nav-h'),
          10
        ) || 72;
        const top    = target.getBoundingClientRect().top + window.scrollY - navH - 16;

        window.scrollTo({ top, behavior: 'smooth' });
      });
    });
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   9. STAT CARD REVEAL — Trigger top-border animation on intersection
   ═══════════════════════════════════════════════════════════════════════════ */
const statReveal = (() => {
  function init() {
    const cards = document.querySelectorAll('.stat-card');
    if (!cards.length) return;

    const observer = new IntersectionObserver(
      entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          observer.unobserve(entry.target);
        });
      },
      { threshold: 0.4 }
    );

    cards.forEach(c => observer.observe(c));
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   10. FOOTER YEAR
   ═══════════════════════════════════════════════════════════════════════════ */
function updateYear() {
  const el = document.getElementById('footerYear');
  if (el) el.textContent = new Date().getFullYear();
}

/* ═══════════════════════════════════════════════════════════════════════════
   11. SCROLL PROGRESS BAR — Thin gradient bar at top of viewport
   ═══════════════════════════════════════════════════════════════════════════ */
const scrollProgress = (() => {
  function init() {
    const bar = document.createElement('div');
    bar.id = 'scroll-progress';
    document.body.prepend(bar);

    window.addEventListener('scroll', () => {
      const total = document.documentElement.scrollHeight - window.innerHeight;
      if (total <= 0) return;
      bar.style.width = (window.scrollY / total * 100) + '%';
    }, { passive: true });
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   12. CURSOR GLOW — Subtle radial glow following mouse (desktop only)
   ═══════════════════════════════════════════════════════════════════════════ */
const cursorGlow = (() => {
  function init() {
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    const el = document.createElement('div');
    el.id = 'cursor-glow';
    document.body.appendChild(el);

    document.addEventListener('mousemove', e => {
      el.style.opacity = '1';
      el.style.transform = `translate(calc(${e.clientX}px - 50%), calc(${e.clientY}px - 50%))`;
    }, { passive: true });

    document.addEventListener('mouseleave', () => { el.style.opacity = '0'; });
  }

  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   YOUTUBE FACADE — 單集頁先顯示縮圖，點擊才換成 YouTube 播放器
   ═══════════════════════════════════════════════════════════════════════════ */
const ytFacade = (() => {
  function init() {
    document.querySelectorAll('.ep-embed__facade[data-yt]').forEach(btn => {
      btn.addEventListener('click', () => {
        const iframe = document.createElement('iframe');
        iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(btn.dataset.yt)}?autoplay=1&rel=0`;
        iframe.title = btn.dataset.title || 'YouTube video';
        iframe.allow = 'accelerometer; autoplay; encrypted-media; gyroscope; picture-in-picture';
        iframe.allowFullscreen = true;
        btn.replaceWith(iframe);
        iframe.focus();
      }, { once: true });
    });
  }
  return { init };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   INIT — Bootstrap all modules
   ═══════════════════════════════════════════════════════════════════════════ */
document.addEventListener('DOMContentLoaded', () => {
  i18n.init();
  nav.init();
  scrollReveal.init();
  ytFacade.init();

  // 其餘模組等瀏覽器畫出第一格之後再啟動。heroCanvas 等模組一開始就讀元素尺寸，
  // 會強迫瀏覽器在第一次繪製前把整頁排版完（首頁實測約 0.23 秒、手機約 1 秒），
  // 首屏因此晚出現。requestAnimationFrame 後再排一個 task，才確定是在繪製之後。
  requestAnimationFrame(() => setTimeout(() => {
    counter.init();
    heroCanvas.init();
    productTilt.init();
    smoothScroll.init();
    statReveal.init();
    scrollProgress.init();
    cursorGlow.init();
    updateYear();
    contentApi.init();
    contactForm.init();
  }, 0));
});

/* ═══════════════════════════════════════════════════════════════════════════
   CONTENT API — 從 content.json 動態載入 FAQ 與 SEO 內容
   ─────────────────────────────────────────────────────────────────────────
   【如何更新文字】
   直接編輯 content.json 的 "faq" 陣列即可新增 / 修改 / 刪除問答，
   無需更動任何 HTML 或 JS 程式碼。
   ═══════════════════════════════════════════════════════════════════════════ */
const contentApi = (() => {
  const FAQ_LIST = document.getElementById('faqList');
  let cachedData = null;

  /**
   * 安全 HTML 轉義 — 防止 XSS（所有來自 JSON 的文字都必須過此函式）
   * 將 & < > " ' 轉換為 HTML 實體，使任何 HTML 標籤無法被執行
   */
  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#x27;');
  }

  /**
   * 驗證 FAQ 資料結構，防止格式異常資料進入 DOM
   * 確保 id 僅包含英數字與連字號（防止 id 注入）
   */
  function validateFaqItem(item) {
    if (typeof item !== 'object' || item === null) return false;
    if (typeof item.question !== 'string' || !item.question.trim()) return false;
    if (typeof item.answer !== 'string' || !item.answer.trim()) return false;
    if (typeof item.id !== 'string' || !/^[a-z0-9-]+$/.test(item.id)) return false;
    return true;
  }

  /** 渲染單一 FAQ 項目（純 DOM API，無 innerHTML，防 XSS） */
  function renderFaqItem(item, index) {
    const safeId  = esc(item.id);
    const btnId   = `faq-btn-${safeId}`;
    const bodyId  = `faq-body-${safeId}`;

    // ── 外層容器 ──────────────────────────────────────────────────────────
    const li = document.createElement('div');
    li.className = 'faq-item';
    li.setAttribute('role', 'listitem');
    li.setAttribute('data-reveal', '');
    li.setAttribute('data-reveal-delay', String(index * 60));

    // ── 按鈕 ──────────────────────────────────────────────────────────────
    const btn = document.createElement('button');
    btn.className = 'faq-item__btn';
    btn.id = btnId;
    btn.type = 'button';
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-controls', bodyId);

    const qSpan = document.createElement('span');
    qSpan.className = 'faq-item__question';
    qSpan.textContent = item.question;   // textContent — 完全安全
    btn.appendChild(qSpan);

    if (item.category) {
      const tag = document.createElement('span');
      tag.className = 'faq-item__tag';
      tag.setAttribute('aria-hidden', 'true');
      tag.textContent = item.category;   // textContent — 完全安全
      btn.appendChild(tag);
    }

    // SVG 圖示（靜態，不包含任何使用者資料）
    const svgNS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('class', 'faq-item__icon');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(svgNS, 'path');
    path.setAttribute('d', 'M8 2v12M2 8h12');
    path.setAttribute('stroke-linecap', 'round');
    svg.appendChild(path);
    btn.appendChild(svg);

    // ── 展開區域 ──────────────────────────────────────────────────────────
    const body = document.createElement('div');
    body.className = 'faq-item__body';
    body.id = bodyId;
    body.setAttribute('role', 'region');
    body.setAttribute('aria-labelledby', btnId);

    const inner = document.createElement('div');
    inner.className = 'faq-item__inner';

    const answer = document.createElement('p');
    answer.className = 'faq-item__answer';
    answer.textContent = item.answer;    // textContent — 完全安全

    inner.appendChild(answer);
    body.appendChild(inner);

    li.appendChild(btn);
    li.appendChild(body);

    // ── 手風琴互動 ────────────────────────────────────────────────────────
    btn.addEventListener('click', () => {
      const isOpen = li.classList.contains('is-open');
      FAQ_LIST.querySelectorAll('.faq-item.is-open').forEach(el => {
        el.classList.remove('is-open');
        el.querySelector('.faq-item__btn').setAttribute('aria-expanded', 'false');
      });
      if (!isOpen) {
        li.classList.add('is-open');
        btn.setAttribute('aria-expanded', 'true');
      }
    });

    return li;
  }



  function renderFaqList(data, lang) {
    if (!FAQ_LIST || !data) return;
    const key = lang === 'ja' ? 'faq_ja' : lang === 'en' ? 'faq_en' : 'faq';
    const items = (data[key] || data.faq || []).filter(validateFaqItem).slice(0, 30);
    if (!items.length) return;

    FAQ_LIST.innerHTML = '';
    const fragment = document.createDocumentFragment();
    items.forEach((item, i) => fragment.appendChild(renderFaqItem(item, i)));
    FAQ_LIST.appendChild(fragment);

    const obs = new IntersectionObserver(entries => {
      entries.forEach(e => {
        if (!e.isIntersecting) return;
        e.target.classList.add('is-visible');
        obs.unobserve(e.target);
      });
    }, { rootMargin: '0px 0px -40px 0px', threshold: 0.1 });
    FAQ_LIST.querySelectorAll('[data-reveal]').forEach(el => {
      const d = el.getAttribute('data-reveal-delay');
      if (d) el.style.transitionDelay = `${d}ms`;
      obs.observe(el);
    });
  }

  async function init() {
    if (!FAQ_LIST) return;
    try {
      const res = await fetch('content.json');
      if (!res.ok) throw new Error('content.json fetch failed');
      cachedData = await res.json();
      renderFaqList(cachedData, i18n.current());
    } catch (e) {
      if (FAQ_LIST) FAQ_LIST.closest('section')?.remove();
    }
  }

  function refresh() {
    if (cachedData) renderFaqList(cachedData, i18n.current());
  }

  return { init, refresh };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   CONTACT FORM — 客戶端驗證 + Honeypot 防機器人
   ═══════════════════════════════════════════════════════════════════════════ */
const contactForm = (() => {
  // Email 格式驗證（RFC 5321 簡化版）
  const EMAIL_RE = /^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*\.[a-zA-Z]{2,}$/;
  // 電話格式：7-30 碼，允許數字、空格、+、-、()
  const TEL_RE   = /^[\d\s\+\-\(\)]{7,30}$/;

  function setError(inputEl, errId, msg) {
    inputEl.classList.add('is-invalid');
    inputEl.classList.remove('is-valid');
    const errEl = document.getElementById(errId);
    if (errEl) errEl.textContent = msg;
  }

  function clearError(inputEl, errId) {
    inputEl.classList.remove('is-invalid');
    inputEl.classList.add('is-valid');
    const errEl = document.getElementById(errId);
    if (errEl) errEl.textContent = '';
  }

  function validateField(input) {
    const v   = input.value.trim();
    const id  = input.id;
    const err = id.replace('contact-', '') + '-error';

    if (input.required && !v) {
      setError(input, err, '此欄位為必填');
      return false;
    }
    if (id === 'contact-name' && v.length < 2) {
      setError(input, err, '姓名至少需2個字');
      return false;
    }
    if (id === 'contact-email' && v && !EMAIL_RE.test(v)) {
      setError(input, err, '請輸入有效的 Email 格式（例：name@company.com）');
      return false;
    }
    if (id === 'contact-tel' && v && !TEL_RE.test(v)) {
      setError(input, err, '電話格式不正確（例：03-381-4497）');
      return false;
    }
    if (id === 'contact-message' && v.length < 10) {
      setError(input, err, '詢問內容至少需10個字');
      return false;
    }
    clearError(input, err);
    return true;
  }

  function init() {
    const form = document.getElementById('contactForm');
    if (!form) return;

    // 字數計數器（詢問內容）
    const msgArea  = document.getElementById('contact-message');
    const msgCount = document.getElementById('msgCount');
    if (msgArea && msgCount) {
      const MAX = parseInt(msgArea.getAttribute('maxlength') || '2000', 10);
      const updateCount = () => {
        const len = msgArea.value.length;
        msgCount.textContent = `${len} / ${MAX}`;
        msgCount.classList.toggle('is-near-limit', len >= MAX * 0.85 && len < MAX);
        msgCount.classList.toggle('is-at-limit',   len >= MAX);
      };
      msgArea.addEventListener('input', updateCount);
    }

    // 即時驗證（離開欄位時）
    form.querySelectorAll('.form-input, .form-textarea').forEach(input => {
      input.addEventListener('blur', () => validateField(input));
      input.addEventListener('input', () => {
        if (input.classList.contains('is-invalid')) validateField(input);
      });
    });

    // 送出驗證
    form.addEventListener('submit', e => {
      // Honeypot 偵測：若蜜罐欄位有值，代表是機器人，靜默阻止
      const honey = form.querySelector('#contact-url');
      if (honey && honey.value) {
        e.preventDefault();
        return;
      }

      // 逐欄驗證
      const fields  = form.querySelectorAll('.form-input, .form-textarea');
      const allOk   = Array.from(fields).map(f => validateField(f)).every(Boolean);
      if (!allOk) {
        e.preventDefault();
        // 捲動到第一個錯誤欄位
        const firstError = form.querySelector('.is-invalid');
        if (firstError) firstError.focus();
      }
    });
  }

  return { init };
})();
