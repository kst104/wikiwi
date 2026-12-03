#!/usr/bin/env python3
"""
CHM 목차(.hhc) → 챕터 파일명(예: Ch1.htm, 105.htm) ↔ 실제 챕터 제목 매핑 빌더.

검색 결과에서 챕터가 숫자/파일명으로만 보이는 문제를 해결하기 위해,
각 서적 CHM 안의 .hhc 사이트맵을 추출해 (book, chapter_filename) → title 을
books_index.db 의 chapter_titles 테이블에 저장한다.

사용: python3 tools/build_chapter_titles.py
"""
import html
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / 'data'
DB_PATH = DATA_DIR / 'books_index.db'
RAW_DIR = Path.home() / 'llm-wiki' / 'raw'
# 서적 CHM 을 찾을 카테고리 폴더(의학서적·간호학 …)
BOOK_DIRS = [RAW_DIR / '의학서적', RAW_DIR / '간호학']


def find_chm_for_book(book: str) -> Path | None:
    for base in BOOK_DIRS:
        if not base.exists():
            continue
        for ext in ('.CHM', '.chm'):
            p = base / (book + ext)
            if p.exists():
                return p
    return None

NAME_LOCAL_RE = re.compile(
    r'<param\s+name="Name"\s+value="([^"]*)"\s*/?>\s*'
    r'(?:<param\s+name="Local"\s+value="([^"]*)"\s*/?>)?',
    re.IGNORECASE,
)


def find_hhc_in_chm(chm_path: Path, tmpdir: str) -> Path | None:
    listing = subprocess.run(
        ['7z', 'l', str(chm_path)], capture_output=True, text=True
    ).stdout
    hhc_names = re.findall(r'(\S+\.hhc)\s*$', listing, re.IGNORECASE | re.MULTILINE)
    if not hhc_names:
        return None
    name = hhc_names[0]
    subprocess.run(
        ['7z', 'e', str(chm_path), f'-o{tmpdir}', name, '-y'],
        capture_output=True, text=True,
    )
    p = Path(tmpdir) / name
    return p if p.exists() else None


def decode_best_effort(raw: bytes) -> str:
    for enc in ('utf-8', 'cp1252', 'latin-1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def parse_hhc(hhc_path: Path) -> dict[str, str]:
    raw = hhc_path.read_bytes()
    text = decode_best_effort(raw)
    mapping: dict[str, str] = {}
    for name, local in NAME_LOCAL_RE.findall(text):
        if not local:
            continue
        base = Path(unquote(local)).name
        if not base.lower().endswith(('.htm', '.html')):
            continue
        title = html.unescape(name).strip()
        title = re.sub(r'\s+', ' ', title)
        if title and base not in mapping:
            mapping[base] = title
    return mapping


def build_table(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chapter_titles (
            book    TEXT,
            chapter TEXT,
            title   TEXT,
            PRIMARY KEY (book, chapter)
        )
    """)
    conn.commit()


def main():
    conn = sqlite3.connect(str(DB_PATH))
    build_table(conn)

    books = [r[0] for r in conn.execute("SELECT DISTINCT book FROM chunks").fetchall()]
    print(f"인덱싱된 서적 {len(books)}권")

    for book in books:
        chm_path = find_chm_for_book(book)
        if not chm_path:
            print(f"  ⚠️  {book} — CHM 파일을 찾을 수 없어 건너뜀")
            continue

        with tempfile.TemporaryDirectory() as tmpdir:
            hhc = find_hhc_in_chm(chm_path, tmpdir)
            if not hhc:
                print(f"  ⚠️  {book} — .hhc 목차를 찾을 수 없어 건너뜀")
                continue
            mapping = parse_hhc(hhc)

        chapters = [r[0] for r in conn.execute(
            "SELECT DISTINCT chapter FROM chunks WHERE book=?", (book,)
        ).fetchall()]
        matched = 0
        for ch in chapters:
            title = mapping.get(ch)
            if title:
                conn.execute(
                    "INSERT OR REPLACE INTO chapter_titles(book, chapter, title) VALUES (?, ?, ?)",
                    (book, ch, title),
                )
                matched += 1
        conn.commit()
        print(f"  📖 {book} — 챕터 {len(chapters)}개 중 {matched}개 제목 매핑")

    conn.close()
    print("완료")


if __name__ == '__main__':
    main()
