"""Render only the public pages and assets into _site."""
import os
from pathlib import Path
from shutil import copyfile, rmtree
from playwright.sync_api import sync_playwright
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
OUT = ROOT / '_site'


def render(page, slug, name, pages):
    source = ROOT / (slug + '.html')
    page.goto(source.as_uri())
    page.evaluate('document.fonts.ready')
    if slug == 'resume':
        style = page.add_style_tag(content='.page{height:auto!important;overflow:visible!important}')
        heights = page.locator('.page').evaluate_all('els => els.map(e => e.offsetHeight)')
        wrapped = page.locator('.first ul.b li:not(.two),.first .entry-head,.first .skills p').evaluate_all(
            'els => els.filter(e => e.offsetHeight > 20).map(e => e.innerText)')
        style.evaluate('el => el.remove()')
        if len(heights) != 2 or max(heights) > 1052 or wrapped:
            raise ValueError(f'Check print layout: {heights}, wrapped rows {wrapped}')
    path = OUT / f'Katherine_Titterton_{name}.pdf'
    page.pdf(path=path, print_background=True, prefer_css_page_size=True)
    pdf = PdfReader(path)
    if len(pdf.pages) != pages:
        raise ValueError(f'{name}: expected {pages} pages, got {len(pdf.pages)}')
    expected = set(page.locator('a[href^="https://doi.org/"]').evaluate_all(
        'els => els.map(e => e.getAttribute("href"))'))
    actual = {a.get_object().get('/A', {}).get('/URI') for p in pdf.pages for a in (p.annotations or [])}
    if not expected or expected - actual:
        raise ValueError(f'{name}: check DOI links {expected - actual}')
    print(name, pages, 'pages,', len(expected), 'DOIs')
    copyfile(path, OUT / (slug + '.pdf'))
    copyfile(source, OUT / source.name)
    # Serve /resume/ and /cv/ with working relative navigation and in-page anchors.
    sub = OUT / slug
    sub.mkdir()
    html = source.read_text(encoding='utf-8')
    for prefix in ('share/', 'resume.html', 'cv.html', 'Katherine_Titterton_'):
        html = html.replace('href="' + prefix, 'href="../' + prefix)
    (sub / 'index.html').write_text(html, encoding='utf-8')


if __name__ == '__main__':
    if OUT.exists():
        rmtree(OUT)
    (OUT / 'share').mkdir(parents=True)
    for asset in ('index.html', 'share/icon.svg', 'share/card.png', 'share/apple-touch-icon.png'):
        copyfile(ROOT / asset, OUT / asset)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_BIN'))
        page = browser.new_page()
        page.emulate_media(media='print')
        page.route('https://**/*', lambda route: route.abort())
        render(page, 'resume', 'Resume', 2)
        render(page, 'cv', 'CV', 4)
        browser.close()
