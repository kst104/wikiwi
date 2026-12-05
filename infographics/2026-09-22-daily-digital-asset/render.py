import pathlib
from playwright.sync_api import sync_playwright
d = pathlib.Path(__file__).resolve().parent
with sync_playwright() as p:
    b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium-1194/chrome-linux/chrome')
    pg = b.new_page(viewport={'width':1200,'height':1500}, device_scale_factor=1)
    pg.goto((d/'cards.html').as_uri()); pg.wait_for_load_state('networkidle'); pg.evaluate('document.fonts.ready')
    for i in range(1,5):
        el = pg.locator(f'#card{i}')
        ov = el.evaluate('e=>[...e.querySelectorAll(".body")].map(b=>b.scrollHeight>b.clientHeight)')
        ov2 = el.evaluate('e=>{const f=e.querySelector(".foot").getBoundingClientRect(),c=e.getBoundingClientRect();return f.bottom>c.bottom-40}'); print(i, ov, ov2)
        el.screenshot(path=str(d/f'card{i}.png'))
    b.close()
