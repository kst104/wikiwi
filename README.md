# WikiTree

Local Flask wiki application served on port 8090. The repository contains the wiki pages, templates, tools, and generated summary documents used by the local app.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export WIKITREE_SECRET_KEY='replace-with-a-local-secret'
python app.py
```

Open http://127.0.0.1:8090.

`DEEPSEEK_API_KEY` is only required for features that call DeepSeek for search or summarization. The local `data/books_index.db` and runtime logs are intentionally excluded from Git; rebuild or restore the index locally when needed.

## 교재 카테고리 (의학 · 간호)

원서(교재) 카테고리는 `~/llm-wiki/raw/` 하위 폴더로 관리합니다.

| 카테고리 | 폴더 | 원본 페이지 |
| --- | --- | --- |
| 🏥 의학 | `~/llm-wiki/raw/의학서적` | `/raw/medical` |
| 🩺 간호 | `~/llm-wiki/raw/간호학` | `/raw/nursing` |

두 카테고리의 CHM·PDF 는 **하나의 FTS 인덱스**(`data/books_index.db`)에 함께 색인되어 통합검색에서 같이 검색되고, 요약·전체 PDF·챕터 매핑이 모두 동작합니다.

새 폴더(예: 간호학)를 넣은 뒤 색인(=ingest)하려면:

```bash
python3 tools/build_book_index.py            # 모든 카테고리 폴더 색인 (--category 간호 로 한정 가능)
python3 tools/build_chapter_titles.py        # 챕터 파일명 → 실제 챕터 제목 매핑
```

이미 색인된 책은 자동으로 건너뛰므로, 위 두 명령은 언제든 다시 실행해도 안전합니다.
