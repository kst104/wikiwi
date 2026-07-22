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
