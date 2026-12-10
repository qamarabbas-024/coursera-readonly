"""Export Coursera ungraded plugins (SCORM/Articulate Rise iframes) and readings to clean PDFs."""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import requests
from playwright.sync_api import Page

from app.browser.lesson_classifier import item_type_from_href
from app.organizer import sanitize_filename

_PRINT_CSS = """
html, body, #app, .page-wrap, .blocks-lesson, main, section, article, div {
    height: auto !important;
    max-height: none !important;
    overflow: visible !important;
}
body {
    background: #ffffff !important;
    color: #111111 !important;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    line-height: 1.55;
    margin: 0 !important;
    padding: 12px 16px !important;
}
img {
    max-width: 100% !important;
    height: auto !important;
    break-inside: avoid !important;
    page-break-inside: avoid !important;
}
pre, code, table, figure, blockquote {
    break-inside: avoid !important;
    page-break-inside: avoid !important;
}
@media print {
    * {
        -webkit-print-color-adjust: exact !important;
        print-color-adjust: exact !important;
    }
}
"""


def _wait_for_widget_frame(page: Page, timeout_seconds: float = 18.0) -> Any | None:
    """Locate the loaded SCORM/Articulate Rise or third-party widget content iframe."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        frames = list(getattr(page, "frames", []) or [])
        # Prefer Articulate Rise scormcontent/index.html first, then any non-blank child frame.
        ordered = sorted(
            [f for f in frames if f is not page.main_frame],
            key=lambda f: (0 if "scormcontent/index.html" in (f.url or "") else 1),
        )
        for frame in ordered:
            url = (frame.url or "").lower()
            if not url or url == "about:blank" or url.endswith("/blank.html") or "aicccomm" in url:
                continue
            try:
                ready = frame.evaluate(
                    """() => {
                        const txt = (document.body?.innerText || '').trim().toLowerCase();
                        return (
                            txt.length > 40
                            && !txt.includes('your content is loading')
                            && !txt.includes('outside of a supported lms')
                        );
                    }"""
                )
                if ready:
                    return frame
            except Exception:
                continue
        page.wait_for_timeout(500)
    return None


def _scroll_frame_to_load_and_complete(frame: Any) -> None:
    """Scroll all scrollable containers inside a frame so lazy images load and Coursera registers completion."""
    try:
        frame.evaluate(
            """async () => {
                const els = [
                    document.scrollingElement,
                    document.documentElement,
                    document.body,
                    ...document.querySelectorAll('div, main, section, article'),
                ];
                for (const frac of [0.25, 0.5, 0.75, 1.0]) {
                    for (const el of els) {
                        if (el && el.scrollHeight > el.clientHeight + 20) {
                            el.scrollTop = Math.floor(el.scrollHeight * frac);
                        }
                    }
                    await new Promise(r => setTimeout(r, 250));
                }
            }"""
        )
    except Exception:
        pass


def _extract_frame_html(frame: Any, *, reading_mode: bool = False) -> dict[str, Any] | None:
    """Extract self-contained HTML, stylesheets, images, and attached PDF URLs from a frame."""
    js = """(readingMode) => {
        const baseHref = document.baseURI || location.href;
        const headStyles = [...document.querySelectorAll('link[rel="stylesheet"], style')]
            .map(el => el.outerHTML)
            .join('\\n');
        const root = readingMode
            ? (document.querySelector('[data-testid="cml-viewer"], .rc-CML, main, [role="main"]') || document.body)
            : document.body;
        if (!root) return null;
        const clone = root.cloneNode(true);
        for (const el of clone.querySelectorAll('script, noscript, iframe, video, audio')) {
            el.remove();
        }
        if (readingMode) {
            for (const el of clone.querySelectorAll('nav, [role="navigation"], [data-testid="mark-complete"], button')) {
                const txt = (el.innerText || '').trim().toLowerCase();
                if (!txt || /mark as complete|completed|go to next|like|dislike|report/i.test(txt)) {
                    el.remove();
                }
            }
        }
        for (const img of clone.querySelectorAll('img')) {
            const src = img.getAttribute('src') || img.getAttribute('data-src') || '';
            if (src) {
                try { img.setAttribute('src', new URL(src, baseHref).href); } catch (e) {}
            }
            img.removeAttribute('loading');
            img.removeAttribute('srcset');
        }
        const pdfs = [];
        const seenPdf = new Set();
        for (const a of clone.querySelectorAll('a[href]')) {
            const rawHref = a.getAttribute('href') || '';
            if (!rawHref) continue;
            let absHref = rawHref;
            try { absHref = new URL(rawHref, baseHref).href; } catch (e) {}
            a.setAttribute('href', absHref);
            if (/\\.pdf($|\\?)/i.test(absHref) && !seenPdf.has(absHref)) {
                seenPdf.add(absHref);
                pdfs.push({href: absHref, text: (a.innerText || '').trim()});
            }
        }
        return {
            baseHref,
            headStyles,
            bodyHtml: clone.innerHTML,
            textLen: (root.innerText || '').trim().length,
            imgCount: clone.querySelectorAll('img').length,
            pdfs,
        };
    }"""
    try:
        raw = frame.evaluate(js, reading_mode)
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def _download_attached_pdfs(
    pdf_links: list[dict[str, Any]], dest_dir: Path, prefix: str = ""
) -> list[Path]:
    """Download embedded PDF attachments (e.g. Rise course PDFs) directly into dest_dir."""
    saved: list[Path] = []
    for entry in pdf_links:
        href = str(entry.get("href") or "").strip()
        if not href.lower().startswith(("http://", "https://")):
            continue
        raw_name = unquote(Path(urlsplit(href).path).name or "attachment.pdf")
        safe_name = sanitize_filename(Path(raw_name).stem) + ".pdf"
        out_path = dest_dir / f"{prefix}{safe_name}"
        if out_path.exists() and out_path.stat().st_size > 1024:
            saved.append(out_path)
            continue
        try:
            resp = requests.get(href, timeout=25)
            if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                out_path.write_bytes(resp.content)
                saved.append(out_path)
        except Exception:
            continue
    return saved


def export_lesson_to_pdf(
    page: Page,
    lesson_url: str,
    title: str,
    dest_dir: Path,
    *,
    index_prefix: str = "",
    overwrite: bool = False,
) -> tuple[Path | None, list[Path]]:
    """Export an ungradedWidget (iframe) or reading (supplement) to a multi-page PDF with all images."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_title = sanitize_filename(title)
    pdf_path = dest_dir / f"{index_prefix}{safe_title}.pdf"
    if not overwrite and pdf_path.exists() and pdf_path.stat().st_size > 4000:
        return pdf_path, []

    target_clean = lesson_url.split("?")[0].rstrip("/")
    already_on_page = (page.url or "").split("?")[0].rstrip("/") == target_clean
    if not already_on_page:
        page.goto(lesson_url, wait_until="domcontentloaded", timeout=45000)

    item_type = item_type_from_href(lesson_url)
    is_widget = item_type in ("ungradedwidget", "ungraded-widget")

    payload: dict[str, Any] | None = None
    if is_widget:
        widget_frame = _wait_for_widget_frame(page, timeout_seconds=18.0)
        if widget_frame is not None:
            _scroll_frame_to_load_and_complete(widget_frame)
            page.wait_for_timeout(200)
            payload = _extract_frame_html(widget_frame, reading_mode=False)
    else:
        if not already_on_page:
            try:
                page.wait_for_timeout(1200)
            except Exception:
                pass
        payload = _extract_frame_html(page.main_frame, reading_mode=True)

    if not payload or int(payload.get("textLen") or 0) < 20:
        return None, []

    attachments = _download_attached_pdfs(
        payload.get("pdfs") or [], dest_dir, prefix=f"{index_prefix}Attachment - "
    )

    safe_heading = (
        title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<base href=\"{payload['baseHref']}\">"
        f"{payload['headStyles']}"
        f"<style>{_PRINT_CSS}</style>"
        "</head><body>"
        f"<h1 style='margin:0 0 12px 0;padding-bottom:8px;border-bottom:2px solid #2563eb;font-size:20px;'>"
        f"{safe_heading}</h1>"
        f"{payload['bodyHtml']}"
        "</body></html>"
    )

    ctx = page.context
    tab = ctx.new_page()
    try:
        tab.set_content(html, wait_until="domcontentloaded", timeout=20000)
        tab.evaluate(
            """() => Promise.race([
                Promise.all([...document.images].map(
                    i => i.complete ? null : new Promise(r => { i.onload = r; i.onerror = r; })
                )),
                new Promise(r => setTimeout(r, 7000))
            ])"""
        )
        tab.wait_for_timeout(150)
        cdp = ctx.new_cdp_session(tab)
        res = cdp.send(
            "Page.printToPDF",
            {
                "printBackground": True,
                "preferCSSPageSize": False,
                "scale": 0.85,
                "marginTop": 0.4,
                "marginBottom": 0.4,
                "marginLeft": 0.4,
                "marginRight": 0.4,
            },
        )
        pdf_bytes = base64.b64decode(res["data"])
        if len(pdf_bytes) < 3000:
            return None, attachments
        pdf_path.write_bytes(pdf_bytes)
        return pdf_path, attachments
    finally:
        try:
            tab.close()
        except Exception:
            pass
