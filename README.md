# 中文書 ↔ 原文書查詢

A side project for Taiwan Traditional Chinese readers: type a Chinese book title
and find its original — or go the other way and type an English title to find
the Chinese edition. Works across languages (English, Japanese, French…).

```
原子習慣  ──►  Atomic Habits
快思慢想  ──►  Thinking Fast and Slow
Atomic Habits  ──►  原子習慣：細微改變帶來巨大成就的實證法則
James Clear  ──►  [all zh-TW editions by this author]
```

## How it works

Chinese titles are often re-invented rather than translated (*沼澤女孩* is
*Where the Crawdads Sing*), so the pairs are collected and checked by hand in
`data/books.csv`. The site only answers with books on that list; anything else
is shown as not listed yet. The list keeps growing.

## Search modes

| Input | Direction | Example |
|---|---|---|
| Chinese title | Forward → original | `原子習慣` → *Atomic Habits* |
| Original title | Reverse → zh-TW editions | `Atomic Habits` → 原子習慣… |
| Original author name | Author lookup | `James Clear` |

Press **Enter** or click 查詢 to submit.

## Run locally

Needs [uv](https://docs.astral.sh/uv/) and Node.js.

```bash
uv run uvicorn app.main:app --reload      # API at http://localhost:8000

cd frontend
cp .env.example .env.local    # points the site at the local API
npm install && npm run dev    # site at http://localhost:5173
```

No database needed: the API reads `data/books.csv` when it starts. After
editing the list, restart the API to see the change.

Try `/docs` (Swagger UI) or:
```bash
curl -G 'http://localhost:8000/resolve' --data-urlencode 'title=原子習慣'
curl 'http://localhost:8000/resolve?title=Atomic+Habits'
curl 'http://localhost:8000/resolve?title=James+Clear'
```

## Tests

```bash
uv run pytest
uv run pytest --cov=app --cov-report=term-missing
```

## Deploy (Cloudflare Pages + Render)

- **Site** (`frontend/`) on Cloudflare Pages: build command `npm run build`,
  output folder `dist`, root folder `frontend`. Set `VITE_API_URL` to the
  Render API URL.
- **API** on Render, from the `render.yaml` Blueprint. In the Render dashboard,
  set `CORS_ORIGINS` to the Pages site address.

To add or fix books, edit `data/books.csv`; once the change reaches `main`, the
API redeploys with the new list. The free Render API sleeps when idle, so the first search after a
while can take up to a minute.
