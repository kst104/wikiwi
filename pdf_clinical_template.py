"""임상 참고자료 PDF 템플릿 — rlq_pain_report.html 스타일(그린 테마, 뱃지·박스·표) 재사용.

md2pdf.py의 기본 빨강 테마와 별개로, 예방안내·체크리스트 PDF 전용으로 쓰는
더 구조화된(뱃지/경고박스/단계원형번호/표) 템플릿이다.
"""
from __future__ import annotations
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / 'llm-wiki' / 'tools'))
from md2pdf import html_to_pdf  # noqa: E402  (headless Chrome → weasyprint fallback)

CSS = """
  @page { size: A4; margin: 17mm 15mm 18mm 15mm; }
  * { box-sizing: border-box; }
  body { font-family:"Apple SD Gothic Neo","AppleGothic",sans-serif; font-size:10.3pt; line-height:1.62; color:#1a1a1a; margin:0; -webkit-print-color-adjust:exact; print-color-adjust:exact; }
  h1 { font-size:19pt; color:#1e5631; margin:0 0 4px; border-bottom:3px solid #1e5631; padding-bottom:8px; }
  .subtitle { color:#555; font-size:10pt; margin:6px 0 4px; }
  .badge { display:inline-block; background:#e8f4ec; color:#1e5631; border:1px solid #b6dcc3; border-radius:4px; padding:2px 8px; font-size:8.5pt; margin:2px 3px 2px 0; }
  h2 { font-size:13.5pt; color:#1e5631; margin:19px 0 8px; padding-left:9px; border-left:5px solid #2e8b57; }
  h3 { font-size:11.3pt; color:#22623a; margin:13px 0 5px; }
  p { margin:5px 0; }
  table { border-collapse:collapse; width:100%; margin:8px 0 12px; font-size:9.3pt; }
  th, td { border:1px solid #ccd8ce; padding:5px 7px; text-align:left; vertical-align:top; }
  th { background:#1e5631; color:#fff; font-weight:600; }
  tr:nth-child(even) td { background:#f4faf6; }
  .box { border:1px solid #d9c47a; background:#fdf7e3; border-radius:6px; padding:8px 12px; margin:10px 0; }
  .warn { border-color:#e0a3a3; background:#fcecec; }
  .key { border-color:#8ec3a7; background:#eaf6ef; }
  .box .label { font-weight:700; color:#7a5c00; }
  .warn .label { color:#a33; }
  .key .label { color:#1e6b45; }
  pre { background:#1e2833; color:#e6edf3; padding:12px 14px; border-radius:6px; font-size:8.8pt; line-height:1.5; white-space:pre-wrap; }
  ul,ol { margin:5px 0; padding-left:20px; } li { margin:3px 0; }
  .chk li { list-style:none; margin-left:-20px; padding-left:0; }
  .disc { font-size:8.5pt; color:#666; border-top:1px solid #ccc; margin-top:16px; padding-top:8px; }
  .src { font-size:8pt; color:#777; }
  .step { background:#1e5631; color:#fff; border-radius:50%; display:inline-block; width:19px; height:19px; text-align:center; font-size:9pt; line-height:19px; margin-right:5px; }
  .pagebreak { page-break-before: always; }
"""


def wrap_html(title: str, subtitle: str, badges: list[str], body_html: str) -> str:
    badges_html = ''.join(f'<span class="badge">{b}</span>' for b in badges)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<title>{title}</title>
<style>{CSS}</style>
</head>
<body>
<h1>{title}</h1>
<p class="subtitle"><b>{subtitle}</b></p>
<div>{badges_html}</div>
{body_html}
</body>
</html>"""


def render_pdf(html: str, out_path: Path) -> bool:
    import tempfile
    with tempfile.NamedTemporaryFile('w', suffix='.html', delete=False, encoding='utf-8') as f:
        f.write(html)
        html_path = f.name
    ok = html_to_pdf(html_path, str(out_path))
    Path(html_path).unlink(missing_ok=True)
    return ok and out_path.exists()


def page_count(pdf_path: Path) -> int:
    try:
        out = subprocess.run(['pdfinfo', str(pdf_path)], capture_output=True, text=True, timeout=15)
        for line in out.stdout.splitlines():
            if line.startswith('Pages:'):
                return int(line.split(':')[1].strip())
    except Exception:
        pass
    return -1
