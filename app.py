import os
import json
import re
import sqlite3
from pathlib import Path
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, abort, jsonify, send_file, Response

import frontmatter
import markdown
import requests
from markdown.extensions import tables, fenced_code, codehilite, toc

import pdf_clinical_template as clinical_pdf

app = Flask(__name__)
app.secret_key = os.environ.get('WIKITREE_SECRET_KEY', 'local-development-key')

BASE_DIR = Path(__file__).parent
WIKI_DIR = BASE_DIR / 'wiki'
DATA_DIR = BASE_DIR / 'data'
RECENT_FILE = DATA_DIR / 'recent.json'
RAW_DIR = Path.home() / 'llm-wiki' / 'raw'

DEEPSEEK_MODEL = 'deepseek-chat'


def llm_complete(prompt: str, max_tokens: int = 4000, model: str = DEEPSEEK_MODEL) -> str:
    """DeepSeek API 호출 — 검색/요약 등 코드 구성용 LLM 호출의 기본 경로.

    사용자 지침: 별도 지정 없는 한 모든 검색/코드구성 LLM 호출은 DeepSeek을 쓴다.
    """
    api_key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
    if not api_key:
        raise RuntimeError('DEEPSEEK_API_KEY가 설정되지 않았습니다.')
    resp = requests.post(
        'https://api.deepseek.com/chat/completions',
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        json={
            'model': model,
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': max_tokens,
            'temperature': 0.3,
        },
        timeout=180,
    )
    resp.raise_for_status()
    return resp.json()['choices'][0]['message']['content']

DATA_DIR.mkdir(exist_ok=True)

DOMAIN_INFO = {
    'medical': {
        'label': '🏥 의학',
        'color': '#0077cc',
        'folders': {
            'emergency': '응급 (Emergency)',
            'protocols': '프로토콜 (Protocols)',
            'drugs': '약물 (Drugs)',
        }
    },
    'finance': {
        'label': '📈 주식·금융',
        'color': '#00875a',
        'folders': {
            'stocks': '종목분석',
            'analysis': '리서치',
            'reports': '리포트',
        }
    }
}

RAW_SECTIONS = [
    {'id': 'reports',    'label': '📊 증권리포트',    'url': '/raw/reports'},
    {'id': 'medical',    'label': '🏥 의학서적·원본', 'url': '/raw/medical'},
    {'id': 'techdigest', 'label': '📰 테크다이제스트', 'url': '/raw/techdigest'},
]

# ── Helpers ───────────────────────────────────────────────────────────────────

def safe_raw_path(rel):
    """Return resolved Path only if it stays inside RAW_DIR."""
    try:
        target = (RAW_DIR / rel).resolve()
        if str(target).startswith(str(RAW_DIR.resolve())):
            return target
    except Exception:
        pass
    return None


def build_tree():
    tree = {}
    for domain in ['medical', 'finance']:
        domain_path = WIKI_DIR / domain
        if not domain_path.exists():
            continue
        tree[domain] = {'pages': [], 'folders': {}}
        for item in sorted(domain_path.iterdir()):
            if item.is_file() and item.suffix == '.md' and item.name != 'index.md':
                try:
                    post = frontmatter.load(str(item))
                    tree[domain]['pages'].append({
                        'slug': f"{domain}/{item.stem}",
                        'title': post.get('title', item.stem),
                    })
                except Exception:
                    pass
            elif item.is_dir():
                folder_pages = []
                for md in sorted(item.iterdir()):
                    if md.is_file() and md.suffix == '.md':
                        try:
                            post = frontmatter.load(str(md))
                            folder_pages.append({
                                'slug': f"{domain}/{item.name}/{md.stem}",
                                'title': post.get('title', md.stem),
                            })
                        except Exception:
                            pass
                if folder_pages:
                    tree[domain]['folders'][item.name] = folder_pages
    return tree


def get_recent():
    if RECENT_FILE.exists():
        try:
            with open(RECENT_FILE) as f:
                return json.load(f)
        except Exception:
            return []
    return []


def add_recent(slug, title, domain):
    recent = get_recent()
    entry = {'slug': slug, 'title': title, 'domain': domain,
             'time': datetime.now().isoformat()}
    recent = [r for r in recent if r['slug'] != slug]
    recent.insert(0, entry)
    recent = recent[:10]
    with open(RECENT_FILE, 'w') as f:
        json.dump(recent, f, ensure_ascii=False, indent=2)


def resolve_wikilinks(text):
    def replace_link(m):
        slug_name = m.group(1).strip()
        for md in WIKI_DIR.rglob('*.md'):
            if md.stem == slug_name or md.stem == slug_name.replace(' ', '-'):
                parts = md.relative_to(WIKI_DIR).with_suffix('')
                return f'[{slug_name}](/wiki/{parts})'
        return f'[{slug_name}](#)'
    return re.sub(r'\[\[([^\]]+)\]\]', replace_link, text)


def render_md(content):
    content = resolve_wikilinks(content)
    md = markdown.Markdown(extensions=[
        'tables', 'fenced_code', 'codehilite', 'toc', 'nl2br', 'attr_list'
    ], extension_configs={
        'codehilite': {'css_class': 'highlight', 'linenums': False}
    })
    return md.convert(content)


def count_pages():
    counts = {}
    for domain in ['medical', 'finance']:
        domain_path = WIKI_DIR / domain
        counts[domain] = len(list(domain_path.rglob('*.md'))) if domain_path.exists() else 0
    return counts


def base_ctx():
    return dict(tree=build_tree(), recent=get_recent(),
                domain_info=DOMAIN_INFO, raw_sections=RAW_SECTIONS)


# ── Wiki routes ───────────────────────────────────────────────────────────────

@app.route('/')
def home():
    counts = count_pages()
    raw_counts = {}
    if RAW_DIR.exists():
        reports_dir = RAW_DIR / '증권리포트'
        raw_counts['reports'] = len([d for d in reports_dir.iterdir()
                                     if d.is_dir() and not d.name.startswith('_')]) if reports_dir.exists() else 0
        textbooks = RAW_DIR / '의학서적'
        raw_counts['textbooks'] = len(list(textbooks.glob('*.chm')) + list(textbooks.glob('*.pdf'))) if textbooks.exists() else 0
        td = RAW_DIR / 'tech-digest'
        raw_counts['techdigest'] = len(list(td.glob('*.md'))) if td.exists() else 0
    return render_template('home.html', counts=counts, raw_counts=raw_counts,
                           active_slug='', **base_ctx())


@app.route('/wiki/<path:slug>')
def view_page(slug):
    slug = slug.rstrip('/')
    md_path = WIKI_DIR / (slug + '.md')
    if not md_path.exists():
        index_path = WIKI_DIR / slug / 'index.md'
        if index_path.exists():
            md_path = index_path
        else:
            abort(404)

    post = frontmatter.load(str(md_path))
    html = render_md(post.content)
    title = post.get('title', slug.split('/')[-1])
    domain = post.get('domain', slug.split('/')[0] if '/' in slug else 'medical')
    tags = post.get('tags', [])
    date = post.get('date', '')

    add_recent(slug, title, domain)
    return render_template('page.html', html=html, title=title, slug=slug,
                           domain=domain, tags=tags, date=date,
                           active_slug=slug, **base_ctx())


@app.route('/wiki/<path:slug>/edit', methods=['GET', 'POST'])
def edit_page(slug):
    slug = slug.rstrip('/')
    md_path = WIKI_DIR / (slug + '.md')

    if request.method == 'POST':
        content = request.form.get('content', '')
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(content, encoding='utf-8')
        return redirect(url_for('view_page', slug=slug))

    content = md_path.read_text(encoding='utf-8') if md_path.exists() else ''
    domain = slug.split('/')[0] if '/' in slug else 'medical'
    return render_template('edit.html', content=content, slug=slug,
                           title=slug.split('/')[-1], domain=domain,
                           is_new=False, active_slug=slug, **base_ctx())


@app.route('/new', methods=['GET', 'POST'])
def new_page():
    if request.method == 'POST':
        domain = request.form.get('domain', 'medical')
        folder = request.form.get('folder', '')
        filename = request.form.get('filename', '').strip().replace(' ', '-')
        content = request.form.get('content', '')
        if not filename:
            return redirect(url_for('new_page', domain=domain))
        slug = f"{domain}/{folder}/{filename}" if folder else f"{domain}/{filename}"
        md_path = WIKI_DIR / (slug + '.md')
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(content, encoding='utf-8')
        return redirect(url_for('view_page', slug=slug))

    domain = request.args.get('domain', 'medical')
    return render_template('edit.html', content='', slug='', title='새 페이지',
                           domain=domain, is_new=True, active_slug='', **base_ctx())


@app.route('/search')
def search():
    q = request.args.get('q', '').strip()
    wiki_results, book_results, terms = [], [], {}

    if q:
        terms = get_cross_language_terms(q)

        # 위키: 원본 쿼리 + 한글 번역어로 검색
        seen_slugs = set()
        for term in {q, terms['ko']}:
            for r in search_wiki_pages(term):
                if r['slug'] not in seen_slugs:
                    wiki_results.append(r)
                    seen_slugs.add(r['slug'])

        # 서적: 영문 번역어로 검색 (상위 10개)
        book_results = search_books_fts(terms['en'], limit=10)

    return render_template('search.html', q=q,
                           results=wiki_results,
                           book_results=book_results,
                           terms=terms,
                           active_slug='', **base_ctx())


@app.route('/api/preview', methods=['POST'])
def preview():
    content = request.json.get('content', '')
    return jsonify({'html': render_md(content)})


# ── 도서 전문 검색 + AI 요약 ──────────────────────────────────────────────────

DB_PATH    = DATA_DIR / 'books_index.db'
BOOKS_DIR  = Path.home() / 'llm-wiki' / 'raw' / '의학서적'
SUMMARY_DIR = DATA_DIR / 'summaries'
SUMMARY_DIR.mkdir(exist_ok=True)


def _init_summaries_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS summaries (
            book       TEXT,
            chapter    TEXT,
            summary_md TEXT,
            pdf_path   TEXT,
            created_at TEXT,
            PRIMARY KEY (book, chapter)
        )
    """)
    conn.commit()


def find_chm_file(book_name: str):
    for ext in ('.CHM', '.chm'):
        p = BOOKS_DIR / (book_name + ext)
        if p.exists():
            return p
    # 부분 일치 폴백
    for p in BOOKS_DIR.iterdir():
        if p.suffix.lower() == '.chm' and p.stem == book_name:
            return p
    return None


def extract_chapter_text(chm_path: Path, chapter_filename: str) -> str:
    import tempfile, subprocess, html as htmlmod, re
    with tempfile.TemporaryDirectory() as tmpdir:
        subprocess.run(
            ['7z', 'e', str(chm_path), f'-o{tmpdir}', '-r', chapter_filename, '-y'],
            capture_output=True
        )
        htm = Path(tmpdir) / chapter_filename
        if not htm.exists():
            return ''
        raw = htm.read_text(encoding='utf-8', errors='replace')
    raw = re.sub(r'<script[^>]*>.*?</script>', '', raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r'<style[^>]*>.*?</style>',  '', raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r'<[^>]+>', ' ', raw)
    raw = htmlmod.unescape(raw)
    raw = re.sub(r'[ \t]+', ' ', raw)
    raw = re.sub(r'\n{3,}', '\n\n', raw)
    return raw.strip()[:80000]   # Claude 컨텍스트 절약용 상한 — 챕터 후반부(치료·예방)까지 포함되도록 넉넉히


def extract_chapter_fulltext(chm_path: Path, chapter_filename: str) -> str:
    """extract_chapter_text 와 같지만 상한 없이 챕터 전문을 반환하고 문단 구분을 살린다(전체 PDF용)."""
    import tempfile, subprocess, html as htmlmod, re
    with tempfile.TemporaryDirectory() as tmpdir:
        subprocess.run(
            ['7z', 'e', str(chm_path), f'-o{tmpdir}', '-r', chapter_filename, '-y'],
            capture_output=True
        )
        htm = Path(tmpdir) / chapter_filename
        if not htm.exists():
            return ''
        raw = htm.read_text(encoding='utf-8', errors='replace')
    raw = re.sub(r'<script[^>]*>.*?</script>', '', raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r'<style[^>]*>.*?</style>',  '', raw, flags=re.DOTALL | re.IGNORECASE)
    # 블록 태그는 문단/줄바꿈으로 보존해 원문 구조를 최대한 유지
    raw = re.sub(r'</(p|div|h[1-6]|li|tr|table|section|article|blockquote)\s*>', '\n\n', raw, flags=re.IGNORECASE)
    raw = re.sub(r'<br\s*/?>', '\n', raw, flags=re.IGNORECASE)
    raw = re.sub(r'<[^>]+>', ' ', raw)
    raw = htmlmod.unescape(raw)
    raw = re.sub(r'[ \t]+', ' ', raw)
    raw = re.sub(r'\n{3,}', '\n\n', raw)
    return raw.strip()


def build_full_chapter_pdf(book: str, chapter: str, chapter_title: str):
    """원본 교재 챕터 '전문'을 그대로 담은 PDF 생성(요약 아님). SUMMARY_DIR 에 저장."""
    import html as htmlmod
    chm = find_chm_file(book)
    if not chm:
        raise RuntimeError(f'원본 서적 파일을 찾을 수 없습니다: {book}')
    text = extract_chapter_fulltext(chm, chapter)
    if not text:
        raise RuntimeError(f'챕터 전문을 추출할 수 없습니다: {chapter}')
    paras = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]
    body = ''.join('<p>{}</p>'.format(htmlmod.escape(p).replace('\n', '<br>')) for p in paras)
    badges = [f'출처: {book.split("(")[0].strip()[:40]}',
              f'챕터: {chapter_title}',
              f'원본 전문 · {datetime.now().strftime("%Y-%m-%d")}']
    html = clinical_pdf.wrap_html(chapter_title or chapter, '원본 교재 챕터 전문 (AI 요약 아님)', badges, body)
    out = SUMMARY_DIR / f'{_safe_pdf_name(book, chapter, "fullchapter")}.pdf'
    ok = clinical_pdf.render_pdf(html, out)
    return out if ok and out.exists() else None


def generate_summary(text: str, book: str, chapter: str) -> str:
    short_book = book.split('(')[0].strip()[:60]

    prompt = f"""You are a clinical reference editor. Summarize the following medical textbook chapter into a structured 4-page clinical reference (approximately 1,800–2,200 words in Korean, medical terms in English with Korean translation).

Source: {short_book} — {chapter}

Required sections (use ## headers) — Treatment and Prevention are MANDATORY; if the source text discusses them (even briefly), you must extract and include that content, do not stop at Diagnosis:
1. ## 개요 (Overview) — 4–6 bullet points of key clinical points
2. ## 역학·병태생리 (Epidemiology & Pathophysiology) — detailed paragraph(s)
3. ## 임상 증상 (Clinical Features) — key symptoms/signs in bullets or table
4. ## 진단 (Diagnosis) — criteria, imaging, labs in table format if applicable
5. ## 치료 (Treatment/Management) — REQUIRED. Full protocol, drug names/doses, step-by-step approach, dosing tables where available. If the source chapter covers multiple treatment lines (first-line, refractory, etc.), cover each.
6. ## 예방 (Prevention) — REQUIRED. Risk reduction, screening, vaccination, prophylaxis, or monitoring recommendations mentioned in the source. If the source has no explicit prevention content, state the closest applicable secondary-prevention/monitoring guidance instead of omitting the section.
7. ## 핵심 정리 (Key Takeaways) — 3–4 clinical pearls in bullets

Format all drug doses in bold (**drug name dose**). Include key numbers (sensitivity, specificity, incidence) where mentioned. Write in concise clinical style, but do not compress Treatment/Prevention just to save space — expand them fully even if it means the Overview/Epidemiology sections stay brief. Frontmatter at top:

---
title: [chapter topic in Korean (English)]
source: {short_book}
chapter: {chapter}
date: {datetime.now().strftime('%Y-%m-%d')}
domain: medical
tags: [relevant Korean tags, 요약]
---

TEXT TO SUMMARIZE:
{text}"""

    return llm_complete(prompt, max_tokens=6000)


def build_summary_pdf(summary_md: str, book: str, chapter: str) -> Path:
    import subprocess, tempfile
    safe_name = re.sub(r'[^\w가-힣-]', '_', f"{book[:30]}_{chapter.replace('.htm','')}")
    pdf_path = SUMMARY_DIR / f"{safe_name}.pdf"
    md_tmp = SUMMARY_DIR / f"{safe_name}.md"
    md_tmp.write_text(summary_md, encoding='utf-8')

    md2pdf = Path.home() / 'llm-wiki' / 'tools' / 'md2pdf.py'
    if md2pdf.exists():
        subprocess.run(['python3', str(md2pdf), str(md_tmp), '-o', str(pdf_path)],
                       capture_output=True, timeout=30)
    md_tmp.unlink(missing_ok=True)
    return pdf_path if pdf_path.exists() else None


def _init_extra_pdfs_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS extra_pdfs (
            book       TEXT,
            chapter    TEXT,
            kind       TEXT,
            pdf_path   TEXT,
            pages      INTEGER,
            created_at TEXT,
            PRIMARY KEY (book, chapter, kind)
        )
    """)
    conn.commit()


def _safe_pdf_name(book: str, chapter: str, suffix: str) -> str:
    return re.sub(r'[^\w가-힣-]', '_', f"{book[:30]}_{chapter.replace('.htm', '')}_{suffix}")


PREVENTION_BODY_SPEC = """다음 CSS 클래스만 사용해 본문 HTML 조각만 출력하세요(<html>/<head>/<h1>/뱃지는 이미 처리되어 있으니 쓰지 마세요, 설명/코드펜스 없이 조각만):
- <h2>섹션 제목</h2>
- <div class="box key"><span class="label">핵심 예방수칙:</span> ...</div>
- <table><tr><th>...</th>...</tr><tr><td>...</td>...</tr>...</table>
- <div class="box warn"><span class="label">⚠️ 즉시 병원 방문:</span> ...</div>
- <p class="disc">면책: 학습·정리용 참고자료이며 실제 진료는 전문의 판단을 따를 것.</p>

섹션은 최대 3개(핵심 예방수칙 박스 1개 + 표 1개 + 경고 박스 1개)로, 반드시 A4 용지 딱 1페이지 분량(약 350~450 단어)이어야 합니다. 절대 넘치지 않도록 항목 수를 조절하세요."""

CHECKLIST_BODY_SPEC = """체크리스트 본문 HTML을 정확히 두 구간으로 나누어 작성하세요. 각 구간 시작 전에 정확히 이 마커를 한 줄로 넣으세요: <!--PAGE1--> 그리고 <!--PAGE2--> (마커 앞뒤에 다른 텍스트 쓰지 마세요).

각 구간 안에서는 아래 클래스만 사용하고, 체크박스 항목은 반드시 <ul class="chk"><li>☐ 항목</li>...</ul> 형식(글머리 기호 ☐ 필수):
- <h2>섹션 제목</h2>
- <ul class="chk"><li>☐ ...</li></ul>

PAGE1: "초기평가 체크리스트"(병력·활력징후·진찰소견 확인 항목) + "필요 검사 체크리스트" 두 섹션, 각 5~7항목.
PAGE2: "처치·치료 체크리스트" + "퇴원/전원 기준 및 재방문 경고징후 체크리스트" 두 섹션, 각 5~7항목.

각 구간(PAGE1, PAGE2)이 각각 정확히 A4 용지 1페이지에 맞아야 합니다(항목이 너무 많으면 넘치므로 섹션당 5~7항목으로 제한). 마커와 지정된 HTML 조각 외의 설명 텍스트는 절대 출력하지 마세요."""


def _generate_paged_pdf(source_md: str, book: str, chapter: str, chapter_title: str,
                         kind: str, title: str, subtitle: str, body_spec: str,
                         target_pages: int, split_pages: bool) -> tuple:
    """DeepSeek로 본문 생성 → PDF 렌더 → 페이지수 확인 → 목표 페이지수에 안 맞으면 조정 재시도(최대 3회)."""
    badges = [f'출처: {book.split("(")[0].strip()[:40]}', f'챕터: {chapter_title}',
              f'작성: {datetime.now().strftime("%Y-%m-%d")}']
    out_name = _safe_pdf_name(book, chapter, kind)
    out_path = SUMMARY_DIR / f"{out_name}.pdf"

    adjust_hint = ""
    last_pages = -1
    for attempt in range(3):
        prompt = f"""아래는 의학 교과서 챕터를 한국어로 요약한 임상 참고자료입니다. 이를 바탕으로 "{title}" 문서를 작성하세요.

{body_spec}
{adjust_hint}

원본 요약:
{source_md[:6000]}"""
        body = llm_complete(prompt, max_tokens=2200).strip()
        body = re.sub(r'^```[a-zA-Z]*\n', '', body)
        body = re.sub(r'\n```\s*$', '', body)

        if split_pages:
            m1 = re.search(r'<!--PAGE1-->(.*?)<!--PAGE2-->', body, re.S)
            m2 = re.search(r'<!--PAGE2-->(.*)$', body, re.S)
            page1 = m1.group(1).strip() if m1 else body
            page2 = m2.group(1).strip() if m2 else ''
            body_html = f'<div>{page1}</div><div class="pagebreak">{page2}</div>'
        else:
            body_html = body

        html = clinical_pdf.wrap_html(title, subtitle, badges, body_html)
        ok = clinical_pdf.render_pdf(html, out_path)
        if not ok:
            continue
        pages = clinical_pdf.page_count(out_path)
        last_pages = pages
        if pages == target_pages:
            return out_path, pages
        if pages > target_pages:
            adjust_hint = f"\n[중요] 이전 시도는 {pages}페이지가 나와 목표({target_pages}페이지)를 초과했습니다. 항목 수와 문장 길이를 눈에 띄게 줄이세요."
        elif pages >= 0:
            adjust_hint = f"\n[중요] 이전 시도는 {pages}페이지로 목표({target_pages}페이지)보다 짧습니다. 내용을 조금 더 보강하세요."

    return (out_path if out_path.exists() else None), last_pages


def generate_prevention_pdf(summary_md: str, book: str, chapter: str, chapter_title: str) -> tuple:
    return _generate_paged_pdf(
        summary_md, book, chapter, chapter_title,
        kind='prevention', title=f'{chapter_title} — 예방안내', subtitle='환자·보호자용 예방 수칙 요약',
        body_spec=PREVENTION_BODY_SPEC, target_pages=1, split_pages=False,
    )


def generate_checklist_pdf(summary_md: str, book: str, chapter: str, chapter_title: str) -> tuple:
    return _generate_paged_pdf(
        summary_md, book, chapter, chapter_title,
        kind='checklist', title=f'{chapter_title} — 임상 체크리스트', subtitle='초기평가·처치·퇴원기준 체크리스트',
        body_spec=CHECKLIST_BODY_SPEC, target_pages=2, split_pages=True,
    )


def _init_web_summaries_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS web_summaries (
            query        TEXT PRIMARY KEY,
            summary_md   TEXT,
            sources_json TEXT,
            pdf_path     TEXT,
            created_at   TEXT
        )
    """)
    conn.commit()


def web_search(q: str, max_results: int = 6) -> list:
    from ddgs import DDGS
    try:
        raw = DDGS().text(q, max_results=max_results, region='kr-kr')
    except Exception:
        raw = []
    return [
        {'title': r.get('title', ''), 'href': r.get('href', ''), 'body': r.get('body', '')}
        for r in raw
    ]


def generate_web_summary(q: str, results: list) -> str:
    sources_text = '\n\n'.join(
        f"[{i+1}] {r['title']}\n{r['body']}" for i, r in enumerate(results)
    )

    prompt = f"""You are a clinical reference editor. The local medical textbook library has no matching chapter for the query below, so you must answer using the web search snippets provided. Write a structured Korean clinical reference (approximately 500-800 words, medical terms in English with Korean translation).

Query: {q}

Required sections (use ## headers):
1. ## 개요 (Overview) — 3-5 bullet points of key clinical points
2. ## 핵심 내용 (Key Details) — synthesize the search snippets into clinically useful content (definitions, criteria, treatment, etc. as relevant to the query)
3. ## 주의사항 (Caveats) — note that this is web-sourced and not verified against a textbook; flag anything uncertain or conflicting across sources
4. ## 핵심 정리 (Key Takeaways) — 2-3 clinical pearls in bullets

Cite sources inline using [1], [2] etc. matching the numbering below. Frontmatter at top:

---
title: [topic in Korean (English)]
source: 클로드검색 (web)
query: {q}
date: {datetime.now().strftime('%Y-%m-%d')}
domain: medical
tags: [relevant Korean tags, 웹검색, 요약]
---

WEB SEARCH SNIPPETS:
{sources_text}"""

    return llm_complete(prompt, max_tokens=2048)


def _open_db():
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _init_query_cache(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS query_cache (
            query    TEXT PRIMARY KEY,
            en_terms TEXT,
            ko_terms TEXT,
            created_at TEXT
        )
    """)
    conn.commit()


def get_cross_language_terms(q: str) -> dict:
    """쿼리를 한/영 의학용어로 확장. 결과는 DB에 캐싱."""
    import sqlite3

    conn = sqlite3.connect(str(DB_PATH))
    _init_query_cache(conn)

    row = conn.execute(
        'SELECT en_terms, ko_terms FROM query_cache WHERE query=?', (q,)
    ).fetchone()
    if row:
        conn.close()
        return {'en': row[0], 'ko': row[1]}

    # 쿼리가 정상 유니코드인지 확인
    q_clean = q.encode('utf-8').decode('utf-8')
    prompt = (
        'You are a bilingual medical terminology expert.\n'
        f'Search query: [{q_clean}]\n\n'
        'Return ONLY valid JSON, no markdown:\n'
        '{"en":"up to 6 English medical terms/synonyms space-separated",'
        '"ko":"최대 6개 한국어 의학용어 공백구분"}\n\n'
        'Rules:\n'
        '- Include abbreviations (MI, STEMI, PE, DVT, ARDS…)\n'
        '- Include synonyms and related terms\n'
        '- en field: English only\n'
        '- ko field: Korean only\n'
        '- If query is Korean, translate to English for en field\n'
        '- If query is English, translate to Korean for ko field'
    )
    text = llm_complete(prompt, max_tokens=300)

    import json as _json
    text = text.strip()
    m = re.search(r'\{.*\}', text, re.DOTALL)
    if m:
        try:
            data = _json.loads(m.group())
            en_t = data.get('en', q)
            ko_t = data.get('ko', q)
        except Exception:
            en_t, ko_t = q, q
    else:
        en_t, ko_t = q, q

    conn.execute(
        'INSERT OR REPLACE INTO query_cache(query,en_terms,ko_terms,created_at) VALUES(?,?,?,?)',
        (q, en_t, ko_t, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    return {'en': en_t, 'ko': ko_t}


def _fts_query(terms: str) -> str:
    """공백 구분 단어들을 FTS5 OR 쿼리로 변환."""
    words = [w.strip() for w in terms.split() if len(w.strip()) > 1]
    if not words:
        return '""'
    parts = []
    for w in words:
        safe = w.replace('"', '""')
        parts.append(f'"{safe}"')
    return ' OR '.join(parts)


def search_books_fts(q_expanded: str, book_filter: str = '', limit: int = 60):
    """FTS5로 서적 검색, 책·챕터 단위로 묶어 반환."""
    import sqlite3
    if not DB_PATH.exists():
        return []

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    fts_q = _fts_query(q_expanded)
    where_book = 'AND book = ?' if book_filter else ''
    params = [fts_q, book_filter] if book_filter else [fts_q]

    try:
        rows = conn.execute(f"""
            SELECT book, chapter,
                   snippet(chunks, 2, '<mark>', '</mark>', '…', 32) AS snippet,
                   rank
            FROM   chunks
            WHERE  chunks MATCH ?
            {where_book}
            ORDER BY rank
            LIMIT  {limit}
        """, params).fetchall()
    except Exception:
        like = f'%{q_expanded.split()[0] if q_expanded.split() else q_expanded}%'
        rows = conn.execute(f"""
            SELECT book, chapter, content AS snippet, 0 AS rank
            FROM   chunks WHERE content LIKE ? {where_book} LIMIT {limit}
        """, [like, book_filter] if book_filter else [like]).fetchall()

    seen = {}
    for r in rows:
        key = (r['book'], r['chapter'])
        if key not in seen:
            seen[key] = {'book': r['book'], 'chapter': r['chapter'],
                         'chapter_title': _chapter_title(conn, r['book'], r['chapter']),
                         'snippets': [r['snippet']]}
        elif len(seen[key]['snippets']) < 3:
            seen[key]['snippets'].append(r['snippet'])

    conn.close()
    return list(seen.values())


def _chapter_title(conn, book: str, chapter: str) -> str:
    """chapter_titles 테이블에서 실제 챕터 제목 조회. 없으면 파일명에서 확장자만 제거."""
    try:
        row = conn.execute(
            "SELECT title FROM chapter_titles WHERE book=? AND chapter=?", (book, chapter)
        ).fetchone()
    except sqlite3.OperationalError:
        return Path(chapter).stem
    if row and row[0]:
        return row[0]
    return Path(chapter).stem


def search_wiki_pages(q: str):
    """위키 마크다운 페이지 전문 검색."""
    results = []
    ql = q.lower()
    for md in sorted(WIKI_DIR.rglob('*.md')):
        rel = md.relative_to(WIKI_DIR).with_suffix('')
        slug = str(rel)
        domain = slug.split('/')[0] if '/' in slug else 'unknown'
        try:
            post = frontmatter.load(str(md))
            title = post.get('title', md.stem)
            text  = post.content
            if ql in title.lower() or ql in text.lower():
                snippet = next(
                    (line.strip()[:150] for line in text.split('\n') if ql in line.lower()), ''
                )
                results.append({'slug': slug, 'title': title,
                                'domain': domain, 'snippet': snippet})
        except Exception:
            continue
    return results


def book_db_stats():
    if not DB_PATH.exists():
        return None
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    books  = [r[0] for r in conn.execute("SELECT DISTINCT book FROM chunks").fetchall()]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.close()
    return {'books': books, 'chunks': chunks}


@app.route('/search/books')
def search_books():
    q      = request.args.get('q', '').strip()
    book_f = request.args.get('book', '')
    book_results, wiki_results, terms = [], [], {}
    stats  = book_db_stats()

    if q:
        terms = get_cross_language_terms(q)

        # 서적: 영문 확장어로 검색
        book_results = search_books_fts(terms['en'], book_filter=book_f, limit=60)

        # 위키: 한글 확장어로 검색 (상위 6개)
        seen_slugs = set()
        for term in {q, terms['ko']}:
            for r in search_wiki_pages(term):
                if r['slug'] not in seen_slugs and len(wiki_results) < 6:
                    wiki_results.append(r)
                    seen_slugs.add(r['slug'])

    return render_template('book_search.html',
                           q=q, book_f=book_f,
                           results=book_results,
                           wiki_results=wiki_results,
                           terms=terms,
                           stats=stats,
                           active_slug='search/books', **base_ctx())


@app.route('/books/chapter')
def book_chapter():
    """즉시 로딩 페이지 반환 — 실제 요약은 JS가 /api/books/summarize 를 호출."""
    book    = request.args.get('book', '').strip()
    chapter = request.args.get('chapter', '').strip()
    q_back  = request.args.get('q', '')
    if not book or not chapter:
        abort(400)
    conn = sqlite3.connect(str(DB_PATH)) if DB_PATH.exists() else None
    chapter_title = _chapter_title(conn, book, chapter) if conn else Path(chapter).stem
    if conn:
        conn.close()
    return render_template('book_chapter.html',
                           book=book, chapter=chapter, chapter_title=chapter_title, q_back=q_back,
                           active_slug='search/books', **base_ctx())


@app.route('/api/books/summarize')
def api_books_summarize():
    """AI 요약 생성 + 캐시. JSON 반환."""
    import sqlite3
    book    = request.args.get('book', '').strip()
    chapter = request.args.get('chapter', '').strip()
    if not book or not chapter:
        return jsonify({'error': 'book/chapter required'}), 400

    conn = sqlite3.connect(str(DB_PATH))
    _init_summaries_table(conn)

    # ① 캐시 확인
    row = conn.execute(
        'SELECT summary_md, pdf_path, created_at FROM summaries WHERE book=? AND chapter=?',
        (book, chapter)
    ).fetchone()

    if row:
        summary_md, pdf_path, created_at = row
        conn.close()
        has_pdf = pdf_path and Path(pdf_path).exists()
        return jsonify({
            'html':       render_md(summary_md),
            'pdf_url':    f'/books/pdf?p={pdf_path}' if has_pdf else None,
            'cached':     True,
            'created_at': created_at,
        })

    # ② 신규 생성
    try:
        chm = find_chm_file(book)
        if not chm:
            conn.close()
            return jsonify({'error': f'서적 파일을 찾을 수 없습니다: {book}'}), 404

        text = extract_chapter_text(chm, chapter)
        if not text:
            conn.close()
            return jsonify({'error': f'챕터 텍스트를 추출할 수 없습니다: {chapter}'}), 404

        summary_md = generate_summary(text, book, chapter)
        pdf_path   = build_summary_pdf(summary_md, book, chapter)

        conn.execute(
            'INSERT OR REPLACE INTO summaries(book,chapter,summary_md,pdf_path,created_at) VALUES(?,?,?,?,?)',
            (book, chapter, summary_md,
             str(pdf_path) if pdf_path else None,
             datetime.now().isoformat())
        )
        conn.commit()
        conn.close()

        has_pdf = pdf_path and Path(pdf_path).exists()
        return jsonify({
            'html':       render_md(summary_md),
            'pdf_url':    f'/books/pdf?p={pdf_path}' if has_pdf else None,
            'cached':     False,
            'created_at': datetime.now().isoformat(),
        })

    except Exception as e:
        conn.close()
        return jsonify({'error': f'요약 생성 중 오류: {str(e)}'}), 500


def _get_or_make_summary_md(conn, book: str, chapter: str) -> str:
    """이미 생성된 챕터 AI요약이 있으면 재사용, 없으면 새로 생성(예방안내/체크리스트의 소스가 됨)."""
    row = conn.execute(
        'SELECT summary_md FROM summaries WHERE book=? AND chapter=?', (book, chapter)
    ).fetchone()
    if row:
        return row[0]
    chm = find_chm_file(book)
    if not chm:
        raise RuntimeError(f'서적 파일을 찾을 수 없습니다: {book}')
    text = extract_chapter_text(chm, chapter)
    if not text:
        raise RuntimeError(f'챕터 텍스트를 추출할 수 없습니다: {chapter}')
    summary_md = generate_summary(text, book, chapter)
    pdf_path = build_summary_pdf(summary_md, book, chapter)
    conn.execute(
        'INSERT OR REPLACE INTO summaries(book,chapter,summary_md,pdf_path,created_at) VALUES(?,?,?,?,?)',
        (book, chapter, summary_md, str(pdf_path) if pdf_path else None, datetime.now().isoformat())
    )
    conn.commit()
    return summary_md


def _api_extra_pdf(kind: str, generator_fn):
    book    = request.args.get('book', '').strip()
    chapter = request.args.get('chapter', '').strip()
    if not book or not chapter:
        return jsonify({'error': 'book/chapter required'}), 400

    conn = sqlite3.connect(str(DB_PATH))
    _init_summaries_table(conn)
    _init_extra_pdfs_table(conn)

    row = conn.execute(
        'SELECT pdf_path, pages, created_at FROM extra_pdfs WHERE book=? AND chapter=? AND kind=?',
        (book, chapter, kind)
    ).fetchone()
    if row and row[0] and Path(row[0]).exists():
        pdf_path, pages, created_at = row
        conn.close()
        return jsonify({'pdf_url': f'/books/pdf?p={pdf_path}', 'pages': pages,
                         'cached': True, 'created_at': created_at})

    try:
        chapter_title = _chapter_title(conn, book, chapter)
        summary_md = _get_or_make_summary_md(conn, book, chapter)
        pdf_path, pages = generator_fn(summary_md, book, chapter, chapter_title)
        if not pdf_path:
            conn.close()
            return jsonify({'error': f'{kind} PDF 생성 실패'}), 500

        conn.execute(
            'INSERT OR REPLACE INTO extra_pdfs(book,chapter,kind,pdf_path,pages,created_at) VALUES(?,?,?,?,?,?)',
            (book, chapter, kind, str(pdf_path), pages, datetime.now().isoformat())
        )
        conn.commit()
        conn.close()
        return jsonify({'pdf_url': f'/books/pdf?p={pdf_path}', 'pages': pages,
                         'cached': False, 'created_at': datetime.now().isoformat()})
    except Exception as e:
        conn.close()
        return jsonify({'error': f'{kind} PDF 생성 중 오류: {str(e)}'}), 500


@app.route('/api/books/prevention')
def api_books_prevention():
    """예방안내 PDF(A4 1페이지) 생성 + 캐시."""
    return _api_extra_pdf('prevention', generate_prevention_pdf)


@app.route('/api/books/checklist')
def api_books_checklist():
    """임상 체크리스트 PDF(A4 2페이지) 생성 + 캐시."""
    return _api_extra_pdf('checklist', generate_checklist_pdf)


@app.route('/books/websearch')
def book_websearch():
    """즉시 로딩 페이지 반환 — 실제 검색+요약은 JS가 /api/books/websearch 를 호출."""
    q = request.args.get('q', '').strip()
    if not q:
        abort(400)
    return render_template('book_websearch.html',
                           q=q, active_slug='search/books', **base_ctx())


@app.route('/api/books/websearch')
def api_books_websearch():
    """의학서적에 없는 검색어를 인터넷에서 찾아 Claude로 정리. JSON 반환."""
    import sqlite3, json as _json
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({'error': 'q required'}), 400

    conn = sqlite3.connect(str(DB_PATH))
    _init_web_summaries_table(conn)

    key = q.lower()
    row = conn.execute(
        'SELECT summary_md, sources_json, pdf_path, created_at FROM web_summaries WHERE query=?',
        (key,)
    ).fetchone()

    if row:
        summary_md, sources_json, pdf_path, created_at = row
        conn.close()
        has_pdf = pdf_path and Path(pdf_path).exists()
        return jsonify({
            'html':       render_md(summary_md),
            'sources':    _json.loads(sources_json) if sources_json else [],
            'pdf_url':    f'/books/pdf?p={pdf_path}' if has_pdf else None,
            'cached':     True,
            'created_at': created_at,
        })

    try:
        results = web_search(q)
        if not results:
            conn.close()
            return jsonify({'error': f'인터넷 검색 결과가 없습니다: {q}'}), 404

        summary_md = generate_web_summary(q, results)
        pdf_path   = build_summary_pdf(summary_md, '클로드검색', q)

        conn.execute(
            'INSERT OR REPLACE INTO web_summaries(query,summary_md,sources_json,pdf_path,created_at) VALUES(?,?,?,?,?)',
            (key, summary_md, _json.dumps(results, ensure_ascii=False),
             str(pdf_path) if pdf_path else None,
             datetime.now().isoformat())
        )
        conn.commit()
        conn.close()

        has_pdf = pdf_path and Path(pdf_path).exists()
        return jsonify({
            'html':       render_md(summary_md),
            'sources':    results,
            'pdf_url':    f'/books/pdf?p={pdf_path}' if has_pdf else None,
            'cached':     False,
            'created_at': datetime.now().isoformat(),
        })

    except Exception as e:
        conn.close()
        return jsonify({'error': f'인터넷 검색/요약 중 오류: {str(e)}'}), 500


@app.route('/books/pdf')
def book_pdf():
    pdf_path = request.args.get('p', '')
    p = Path(pdf_path)
    if not str(p).startswith(str(SUMMARY_DIR)) or not p.exists():
        abort(404)
    return send_file(str(p), mimetype='application/pdf', as_attachment=False)


@app.route('/books/fullpdf')
def book_fullpdf():
    """원본 교재 챕터 '전문'을 PDF로 생성/캐시 후 새 탭에 표시(AI 요약과 별개).

    AI 요약을 만들지 않고도, 검색으로 방금 찾은 챕터도 즉시 전체 PDF를 받을 수 있다.
    """
    book    = request.args.get('book', '').strip()
    chapter = request.args.get('chapter', '').strip()
    if not book or not chapter:
        abort(400)

    conn = sqlite3.connect(str(DB_PATH))
    _init_extra_pdfs_table(conn)

    # 캐시 확인
    row = conn.execute(
        'SELECT pdf_path FROM extra_pdfs WHERE book=? AND chapter=? AND kind=?',
        (book, chapter, 'fullchapter')
    ).fetchone()
    if row and row[0] and Path(row[0]).exists():
        conn.close()
        return send_file(row[0], mimetype='application/pdf', as_attachment=False)

    try:
        chapter_title = _chapter_title(conn, book, chapter)
        pdf_path = build_full_chapter_pdf(book, chapter, chapter_title)
        if not pdf_path:
            conn.close()
            return Response('전체 챕터 PDF 생성 실패 (원본 서적/챕터를 찾을 수 없습니다).',
                            status=500, mimetype='text/plain; charset=utf-8')
        conn.execute(
            'INSERT OR REPLACE INTO extra_pdfs(book,chapter,kind,pdf_path,pages,created_at) VALUES(?,?,?,?,?,?)',
            (book, chapter, 'fullchapter', str(pdf_path),
             clinical_pdf.page_count(pdf_path), datetime.now().isoformat())
        )
        conn.commit()
        conn.close()
        return send_file(str(pdf_path), mimetype='application/pdf', as_attachment=False)
    except Exception as e:
        conn.close()
        return Response(f'전체 챕터 PDF 생성 중 오류: {e}',
                        status=500, mimetype='text/plain; charset=utf-8')


# ── Raw file serving ──────────────────────────────────────────────────────────

@app.route('/raw/file')
def raw_file():
    rel = request.args.get('p', '')
    path = safe_raw_path(rel)
    if not path or not path.exists() or not path.is_file():
        abort(404)

    suffix = path.suffix.lower()

    if suffix == '.md':
        text = path.read_text(encoding='utf-8', errors='replace')
        html = render_md(text)
        title = path.stem
        return render_template('raw_file.html', html=html, title=title,
                               filepath=rel, active_slug='', **base_ctx())

    if suffix == '.txt':
        text = path.read_text(encoding='utf-8', errors='replace')
        html = f'<pre style="white-space:pre-wrap;font-size:0.9rem">{text}</pre>'
        return render_template('raw_file.html', html=html, title=path.stem,
                               filepath=rel, active_slug='', **base_ctx())

    if suffix == '.pdf':
        return send_file(str(path), mimetype='application/pdf',
                         as_attachment=False)

    # Default: download
    return send_file(str(path), as_attachment=True)


# ── Raw: 증권리포트 ────────────────────────────────────────────────────────────

@app.route('/raw/reports')
def raw_reports():
    reports_dir = RAW_DIR / '증권리포트'
    dates = []
    if reports_dir.exists():
        for d in sorted(reports_dir.iterdir(), reverse=True):
            if d.is_dir() and not d.name.startswith('_') and d.name != '수급MACD':
                corp = list((d / '기업리포트').glob('*.pdf')) if (d / '기업리포트').exists() else []
                ind  = list((d / '산업리포트').glob('*.pdf')) if (d / '산업리포트').exists() else []
                dates.append({
                    'name': d.name,
                    'display': f"{d.name[:4]}-{d.name[4:6]}-{d.name[6:]}",
                    'corp_count': len(corp),
                    'ind_count': len(ind),
                    'total': len(corp) + len(ind),
                })
    return render_template('raw_reports.html', dates=dates,
                           active_slug='raw/reports', **base_ctx())


@app.route('/raw/reports/<date>')
def raw_reports_date(date):
    if not re.match(r'^\d{8}$', date):
        abort(404)
    date_dir = RAW_DIR / '증권리포트' / date
    if not date_dir.exists():
        abort(404)

    corp_dir = date_dir / '기업리포트'
    ind_dir  = date_dir / '산업리포트'
    list_md  = date_dir / '리포트목록.md'

    def file_info(p):
        rel = str(p.relative_to(RAW_DIR))
        return {'name': p.stem, 'filename': p.name, 'rel': rel,
                'url': url_for('raw_file', p=rel)}

    corp_files = sorted([file_info(f) for f in corp_dir.glob('*.pdf')], key=lambda x: x['name']) if corp_dir.exists() else []
    ind_files  = sorted([file_info(f) for f in ind_dir.glob('*.pdf')],  key=lambda x: x['name']) if ind_dir.exists() else []

    list_html = ''
    if list_md.exists():
        list_html = render_md(list_md.read_text(encoding='utf-8', errors='replace'))

    display_date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return render_template('raw_reports_date.html',
                           date=date, display_date=display_date,
                           corp_files=corp_files, ind_files=ind_files,
                           list_html=list_html,
                           active_slug='raw/reports', **base_ctx())


# ── Raw: 의학서적·원본 ─────────────────────────────────────────────────────────

@app.route('/raw/medical')
def raw_medical():
    textbooks_dir = RAW_DIR / '의학서적'
    excerpts_dir  = RAW_DIR / '의학서적발췌'
    original_dir  = RAW_DIR / '의학원본'

    def file_info(p, base=RAW_DIR):
        rel = str(p.relative_to(base))
        return {'name': p.stem, 'filename': p.name, 'suffix': p.suffix.lower(),
                'rel': rel, 'url': url_for('raw_file', p=rel)}

    textbooks = []
    if textbooks_dir.exists():
        for f in sorted(textbooks_dir.iterdir()):
            if f.suffix.lower() in ('.chm', '.pdf') and f.is_file():
                textbooks.append(file_info(f))

    excerpts = []
    if excerpts_dir.exists():
        for f in sorted(excerpts_dir.iterdir()):
            if f.suffix.lower() in ('.txt', '.md', '.hhc') and f.is_file():
                excerpts.append(file_info(f))

    originals = {}
    if original_dir.exists():
        for sub in sorted(original_dir.iterdir()):
            if sub.is_dir():
                files = []
                for f in sorted(sub.iterdir()):
                    if f.is_file() and not f.name.startswith('.'):
                        files.append(file_info(f))
                if files:
                    originals[sub.name] = files

    return render_template('raw_medical.html',
                           textbooks=textbooks, excerpts=excerpts,
                           originals=originals,
                           active_slug='raw/medical', **base_ctx())


# ── Raw: 테크다이제스트 ───────────────────────────────────────────────────────

@app.route('/raw/techdigest')
def raw_techdigest():
    td_dir = RAW_DIR / 'tech-digest'
    entries = []
    if td_dir.exists():
        mds = {f.stem: f for f in td_dir.glob('*.md')}
        pdfs = {f.stem: f for f in td_dir.glob('*.pdf')}
        for stem in sorted(mds.keys(), reverse=True):
            md_f  = mds[stem]
            pdf_f = pdfs.get(stem)
            md_rel  = str(md_f.relative_to(RAW_DIR))
            pdf_rel = str(pdf_f.relative_to(RAW_DIR)) if pdf_f else None
            entries.append({
                'date': stem,
                'md_url':  url_for('raw_file', p=md_rel),
                'pdf_url': url_for('raw_file', p=pdf_rel) if pdf_rel else None,
            })
    return render_template('raw_techdigest.html', entries=entries,
                           active_slug='raw/techdigest', **base_ctx())


# ── Raw home (overview) ───────────────────────────────────────────────────────

@app.route('/raw')
def raw_home():
    return redirect(url_for('raw_reports'))


# ── Error handlers ────────────────────────────────────────────────────────────

# ── 라이브러리 + 정리 ─────────────────────────────────────────

@app.route('/library')
def library():
    import sqlite3
    summaries = []
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        rows = conn.execute(
            "SELECT book, chapter, summary_md, pdf_path, created_at FROM summaries ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
        for r in rows:
            m = re.search(r'^title:\s*(.+)$', r[2], re.MULTILINE)
            title = m.group(1).strip() if m else r[1]
            summaries.append({
                'book': r[0], 'chapter': r[1], 'title': title,
                'has_pdf': bool(r[3] and Path(r[3]).exists()),
                'pdf_path': r[3], 'date': r[4][:10],
                'short_book': r[0].split('(')[0].strip()[:40],
                'view_url': url_for('book_chapter', book=r[0], chapter=r[1]),
                'pdf_url': f"/books/pdf?p={r[3]}" if r[3] and Path(r[3]).exists() else None,
            })

    # 주간정리 페이지 목록
    weekly_dir = WIKI_DIR / '주간정리'
    weekly_pages = []
    if weekly_dir.exists():
        for md in sorted(weekly_dir.glob('*.md'), reverse=True):
            weekly_pages.append({'slug': f"주간정리/{md.stem}", 'title': md.stem})

    # organize_state
    state_file = DATA_DIR / 'organize_state.json'
    last_run = '없음'
    if state_file.exists():
        s = json.loads(state_file.read_text(encoding='utf-8'))
        last_run = s.get('last_run', '없음')[:16].replace('T', ' ')

    return render_template('library.html',
                           summaries=summaries,
                           weekly_pages=weekly_pages,
                           last_run=last_run,
                           active_slug='library', **base_ctx())


@app.route('/organize', methods=['GET', 'POST'])
def organize():
    """수동 정리 트리거 — POST 시 백그라운드 실행 후 결과 반환."""
    if request.method == 'POST':
        import subprocess
        force = request.json.get('force', False) if request.is_json else False
        cmd = ['python3', str(BASE_DIR / 'tools' / 'weekly_organize.py')]
        if force:
            cmd.append('--force')
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=300,
            env={**__import__('os').environ,
                 'ANTHROPIC_API_KEY': __import__('os').environ.get('ANTHROPIC_API_KEY', '')}
        )
        log_out = result.stdout + result.stderr
        return jsonify({'ok': result.returncode == 0, 'log': log_out})
    return redirect(url_for('library'))


@app.errorhandler(404)
def not_found(e):
    return render_template('home.html', counts={}, raw_counts={},
                           error='페이지를 찾을 수 없습니다.',
                           active_slug='', **base_ctx()), 404


if __name__ == '__main__':
    app.run(debug=True, port=8090, threaded=True)
