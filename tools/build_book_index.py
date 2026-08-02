#!/usr/bin/env python3
"""
CHM 의학서적 → SQLite FTS5 인덱스 빌더
사용: python3 tools/build_book_index.py [--book "파일명.CHM"]
"""
import sys, re, html, sqlite3, subprocess, tempfile, argparse
from pathlib import Path

BASE_DIR   = Path(__file__).parent.parent
DATA_DIR   = BASE_DIR / 'data'
DB_PATH    = DATA_DIR / 'books_index.db'
RAW_DIR    = Path.home() / 'llm-wiki' / 'raw'
# 원서(교재) 카테고리 폴더 → 하나의 FTS DB 로 함께 색인한다.
BOOK_DIRS  = {
    '의학': RAW_DIR / '의학서적',
    '간호': RAW_DIR / '간호학',
}
BOOKS_DIR  = BOOK_DIRS['의학']   # 하위 호환

DATA_DIR.mkdir(exist_ok=True)

CHUNK_SIZE = 600   # 청크당 문자 수
CHUNK_STEP = 400   # 슬라이딩 간격

def strip_html(text: str) -> str:
    text = re.sub(r'<script[^>]*>.*?</script>', ' ', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<style[^>]*>.*?</style>',  ' ', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = html.unescape(text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def index_chm(conn: sqlite3.Connection, chm_path: Path, verbose=True):
    book_name = chm_path.stem
    # 이미 인덱싱된 책이면 스킵
    existing = conn.execute('SELECT COUNT(*) FROM chunks WHERE book=?', (book_name,)).fetchone()[0]
    if existing > 0:
        if verbose:
            print(f"  ⏭  {book_name} — 이미 인덱싱됨 ({existing}청크), 스킵")
        return existing

    if verbose:
        print(f"  📖 {book_name} 인덱싱 중...", end=' ', flush=True)

    count = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        # -r 로 재귀 추출, -y 자동 승인
        result = subprocess.run(
            ['7z', 'e', str(chm_path), f'-o{tmpdir}', '*.htm', '-r', '-y'],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            # .HTM 대문자도 시도
            result = subprocess.run(
                ['7z', 'e', str(chm_path), f'-o{tmpdir}', '*.HTM', '-r', '-y'],
                capture_output=True, text=True
            )

        htm_files = sorted(Path(tmpdir).glob('*.htm')) + sorted(Path(tmpdir).glob('*.HTM'))
        for htm in htm_files:
            try:
                raw = htm.read_text(encoding='utf-8', errors='replace')
                text = strip_html(raw)
                if len(text) < 150:
                    continue
                chapter = htm.name
                # 슬라이딩 청크
                for i in range(0, len(text), CHUNK_STEP):
                    chunk = text[i:i + CHUNK_SIZE]
                    if len(chunk) < 80:
                        continue
                    conn.execute(
                        'INSERT INTO chunks(book, chapter, content) VALUES (?,?,?)',
                        (book_name, chapter, chunk)
                    )
                    count += 1
            except Exception:
                pass

    conn.commit()
    if verbose:
        print(f"{count}청크")
    return count


def build_index(book_filter=None, category=None, verbose=True):
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks
        USING fts5(book, chapter, content, tokenize='unicode61')
    """)

    dirs = BOOK_DIRS
    if category:
        dirs = {k: v for k, v in BOOK_DIRS.items() if category.lower() in k.lower()}

    chm_files = []
    for cat, d in dirs.items():
        if not d.exists():
            if verbose:
                print(f"  (없음) {cat}: {d} — 건너뜀")
            continue
        found = sorted(list(d.glob('*.CHM')) + list(d.glob('*.chm')))
        if verbose:
            print(f"  {cat}: {len(found)}권 ({d})")
        chm_files.extend(found)

    if book_filter:
        chm_files = [f for f in chm_files
                     if book_filter.lower() in f.name.lower()]

    if verbose:
        print(f"대상 서적: {len(chm_files)}권")

    total = 0
    for chm in chm_files:
        total += index_chm(conn, chm, verbose=verbose)

    conn.close()
    if verbose:
        print(f"\n✅ 완료 — 총 {total}청크 인덱싱됨")
    return total


def db_stats():
    if not DB_PATH.exists():
        return None
    conn = sqlite3.connect(str(DB_PATH))
    books  = conn.execute("SELECT DISTINCT book FROM chunks").fetchall()
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.close()
    return {'books': [b[0] for b in books], 'chunks': chunks}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--book', help='특정 책 이름 필터 (부분 일치)')
    parser.add_argument('--category', help="카테고리 필터 (예: '간호', '의학')")
    parser.add_argument('--stats', action='store_true', help='인덱스 현황만 출력')
    args = parser.parse_args()

    if args.stats:
        s = db_stats()
        if s:
            print(f"인덱싱된 책: {len(s['books'])}권, 총 {s['chunks']}청크")
            for b in s['books']:
                print(f"  - {b}")
        else:
            print("인덱스 없음")
    else:
        build_index(book_filter=args.book, category=args.category)
