#!/usr/bin/env python3
"""
WikiTree 주간 자동 정리 스크립트
매주 화요일 07:00 launchd 실행
"""
import os, sys, json, sqlite3, re
from pathlib import Path
from datetime import datetime, timedelta

import requests

BASE_DIR   = Path(__file__).parent.parent
WIKI_DIR   = BASE_DIR / 'wiki'
DATA_DIR   = BASE_DIR / 'data'
RAW_DIR    = Path.home() / 'llm-wiki' / 'raw'
DB_PATH    = DATA_DIR / 'books_index.db'
STATE_FILE = DATA_DIR / 'organize_state.json'
LOG_FILE   = DATA_DIR / 'organize.log'


def llm_complete(prompt: str, max_tokens: int = 4000) -> str:
    """DeepSeek API 호출 — 사용자 지침에 따라 코드구성 LLM 호출은 기본 DeepSeek."""
    api_key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
    if not api_key:
        raise RuntimeError('DEEPSEEK_API_KEY가 설정되지 않았습니다.')
    resp = requests.post(
        'https://api.deepseek.com/chat/completions',
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
        json={
            'model': 'deepseek-chat',
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': max_tokens,
            'temperature': 0.3,
        },
        timeout=180,
    )
    resp.raise_for_status()
    return resp.json()['choices'][0]['message']['content']

# ── 상태 관리 ─────────────────────────────────────────────────

def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding='utf-8'))
    return {'last_run': '2000-01-01T00:00:00', 'processed': []}

def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')

def log(msg: str):
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f"[{ts}] {msg}"
    print(line)
    with open(LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(line + '\n')

# ── 신규 자료 수집 ────────────────────────────────────────────

def _latest_mtime(path: Path) -> float:
    """폴더/파일 트리에서 가장 최근 수정시각(epoch)을 구한다. 폴더명 날짜가 아니라
    실제 파일 생성/추가 시각 기준으로 '새 자료'를 판정하기 위함 — 같은 날 여러 번
    실행돼도 그날 나중에 추가된 파일을 놓치지 않는다."""
    if path.is_file():
        return path.stat().st_mtime
    latest = path.stat().st_mtime
    for sub in path.rglob('*'):
        if sub.is_file():
            latest = max(latest, sub.stat().st_mtime)
    return latest

def new_report_dates(since: datetime) -> list:
    d = RAW_DIR / '증권리포트'
    if not d.exists():
        return []
    since_ts = since.timestamp()
    dates = []
    for item in sorted(d.iterdir()):
        if item.is_dir() and re.match(r'^\d{8}$', item.name):
            try:
                if _latest_mtime(item) > since_ts:
                    corp = len(list((item / '기업리포트').glob('*.pdf'))) if (item / '기업리포트').exists() else 0
                    ind  = len(list((item / '산업리포트').glob('*.pdf'))) if (item / '산업리포트').exists() else 0
                    dates.append({'date': item.name, 'display': f"{item.name[:4]}-{item.name[4:6]}-{item.name[6:]}", 'corp': corp, 'ind': ind})
            except Exception:
                pass
    return dates

def new_techdigest_dates(since: datetime) -> list:
    d = RAW_DIR / 'tech-digest'
    if not d.exists():
        return []
    since_ts = since.timestamp()
    entries = []
    for f in sorted(d.glob('*.md')):
        try:
            if _latest_mtime(f) > since_ts:
                entries.append(f.stem)
        except Exception:
            pass
    return entries

def new_summaries(since: datetime) -> list:
    if not DB_PATH.exists():
        return []
    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute(
        "SELECT book, chapter, summary_md, pdf_path, created_at FROM summaries WHERE created_at > ? ORDER BY created_at",
        (since.isoformat(),)
    ).fetchall()
    conn.close()
    return [{'book': r[0], 'chapter': r[1], 'summary_md': r[2],
             'pdf_path': r[3], 'created_at': r[4]} for r in rows]

def new_wiki_pages(since: datetime) -> list:
    pages = []
    for md in WIKI_DIR.rglob('*.md'):
        if md.stat().st_mtime > since.timestamp():
            rel = str(md.relative_to(WIKI_DIR).with_suffix(''))
            pages.append(rel)
    return pages

# ── AI 주간 요약 생성 ─────────────────────────────────────────

def generate_weekly_digest(reports, digests, summaries, new_pages, week_str) -> str:
    context = []
    if reports:
        context.append(f"## 새 증권리포트 ({len(reports)}일치)\n" +
            '\n'.join(f"- {r['display']}: 기업 {r['corp']}건 + 산업 {r['ind']}건" for r in reports))
    if digests:
        context.append(f"## 새 테크다이제스트 ({len(digests)}일치)\n" +
            '\n'.join(f"- {d}" for d in digests))
    if summaries:
        context.append(f"## 검색하며 생성한 AI 요약 ({len(summaries)}건)\n" +
            '\n'.join(f"- {s['book'][:40]} / {s['chapter']} ({s['created_at'][:10]})" for s in summaries))
    if new_pages:
        context.append(f"## 새/수정된 위키 페이지 ({len(new_pages)}건)\n" +
            '\n'.join(f"- {p}" for p in new_pages[:20]))

    if not context:
        return None

    prompt = f"""다음은 WikiTree ({week_str})에 새로 추가된 자료 현황입니다.

{chr(10).join(context)}

이를 바탕으로 아래 형식의 주간 정리 마크다운 페이지를 작성해주세요:

---
title: {week_str} 주간 정리
tags: [주간정리, 자동생성]
date: {datetime.now().strftime('%Y-%m-%d')}
domain: finance
---

# {week_str} 주간 자료 정리

## 이번 주 요약
(2-3줄로 이번 주 핵심 내용 요약)

## 📊 증권 리포트
(새 리포트 날짜별 목록, 링크 포함 - /raw/reports/YYYYMMDD 형식)

## 📰 테크 다이제스트
(새 다이제스트 날짜별 목록, 링크 포함 - /wiki/finance/techdigest/YYYY-MM-DD 형식)

## 🏥 의학서 AI 요약
(새로 생성된 의학서 요약 목록, 링크 포함 - /books/chapter?book=...&chapter=... 형식)

## 📝 새 위키 페이지
(새로 추가/수정된 위키 페이지는 도메인·카테고리별로 건수만 묶어서 요약하고, 페이지가 10건을 넘으면 개별 목록 대신 요약 문장으로 작성)

## 다음 주 확인 사항
(주목할 트렌드나 후속 확인이 필요한 내용 2-3개)

중요: 마크다운 파일 내용만 출력하세요. 앞뒤에 ```markdown 같은 코드펜스를 절대 붙이지 마세요."""

    text = llm_complete(prompt, max_tokens=4000).strip()
    if text.startswith('```'):
        text = re.sub(r'^```[a-zA-Z]*\n', '', text)
        text = re.sub(r'\n```\s*$', '', text)
    return text

# ── 라이브러리 인덱스 페이지 업데이트 ────────────────────────

def update_library_index():
    if not DB_PATH.exists():
        return
    conn = sqlite3.connect(str(DB_PATH))
    rows = conn.execute(
        "SELECT book, chapter, summary_md, pdf_path, created_at FROM summaries ORDER BY created_at DESC"
    ).fetchall()
    conn.close()

    if not rows:
        return

    lines = [
        "---",
        "title: AI 요약 라이브러리",
        "tags: [라이브러리, AI요약, 자동생성]",
        f"date: {datetime.now().strftime('%Y-%m-%d')}",
        "domain: medical",
        "---",
        "",
        "# 📚 AI 요약 라이브러리",
        "",
        f"> 총 {len(rows)}건 · 마지막 갱신: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
    ]

    # 책별 그룹
    by_book = {}
    for r in rows:
        b = r[0]
        if b not in by_book:
            by_book[b] = []
        # 제목 추출 (frontmatter에서)
        m = re.search(r'^title:\s*(.+)$', r[2], re.MULTILINE)
        title = m.group(1).strip() if m else r[1]
        by_book[b].append({
            'chapter': r[1], 'title': title,
            'has_pdf': bool(r[3] and Path(r[3]).exists()),
            'date': r[4][:10], 'pdf_path': r[3]
        })

    for book, items in by_book.items():
        short = book.split('(')[0].strip()[:50]
        lines.append(f"## 📖 {short}")
        lines.append("")
        lines.append("| 챕터 | 제목 | 날짜 | PDF |")
        lines.append("|------|------|------|-----|")
        for item in items:
            link = f"[보기](/books/chapter?book={book}&chapter={item['chapter']})"
            pdf  = f"[PDF](/books/pdf?p={item['pdf_path']})" if item['has_pdf'] else "—"
            lines.append(f"| {item['chapter']} | {item['title']} | {item['date']} | {pdf} |")
        lines.append("")

    out_path = WIKI_DIR / 'medical' / 'ai-library.md'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text('\n'.join(lines), encoding='utf-8')
    log(f"라이브러리 인덱스 갱신: {out_path}")

# ── 메인 ──────────────────────────────────────────────────────

def organize(force=False):
    state = load_state()
    since = datetime.fromisoformat(state['last_run'])
    now   = datetime.now()

    # ISO 주차
    week_str = now.strftime('%Y-W%V')
    log(f"=== 주간 정리 시작: {week_str} (기준: {since.strftime('%Y-%m-%d %H:%M')}) ===")

    reports  = new_report_dates(since)
    digests  = new_techdigest_dates(since)
    sums     = new_summaries(since)
    pages    = new_wiki_pages(since)

    log(f"새 자료: 증권리포트 {len(reports)}일, 테크다이제스트 {len(digests)}일, AI요약 {len(sums)}건, 위키페이지 {len(pages)}건")

    has_new = reports or digests or sums or pages

    if has_new or force:
        # 주간 정리 페이지 생성
        digest_md = generate_weekly_digest(reports, digests, sums, pages, week_str)
        if digest_md:
            out_dir = WIKI_DIR / '주간정리'
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"{week_str}.md"
            out_path.write_text(digest_md, encoding='utf-8')
            log(f"주간 정리 페이지 생성: {out_path}")

        # 라이브러리 인덱스 갱신
        update_library_index()
    else:
        log("새 자료 없음 — 라이브러리 인덱스만 갱신")
        update_library_index()

    state['last_run'] = now.isoformat()
    save_state(state)
    log("=== 정리 완료 ===")
    return has_new


if __name__ == '__main__':
    force = '--force' in sys.argv
    organize(force=force)
