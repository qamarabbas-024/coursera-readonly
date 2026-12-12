"""Course and lesson discovery using Playwright on authenticated Coursera pages."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.browser.lesson_classifier import is_video_lesson
from app.browser.selectors import (
    COURSE_LINK_SELECTOR,
    DIALOG_MODAL_SELECTOR,
    ENROLL_BUTTON_SELECTOR,
    ENROLL_WAIT_SELECTOR,
    ENROLLED_CONTENT_LINK_SELECTOR,
    GO_TO_COURSE_BUTTON_SELECTOR,
    LECTURE_LINK_SELECTOR,
    MODAL_ENROLL_CONFIRM_SELECTOR,
    MODULE_CONTENT_WAIT_SELECTOR,
    MODULE_WEEK_LINK_SELECTOR,
    MY_LEARNING_CARD_LINK_SELECTOR,
    MY_LEARNING_MAIN_COURSE_LINK_SELECTOR,
    PAGE_HEADING_SELECTOR,
    SPEC_EXPAND_BUTTON_SELECTOR,
    SPEC_SCOPED_COURSE_LINK_SELECTOR,
    SPECIALIZATION_LINK_SELECTOR,
    module_link_selector,
)
from app.browser.selectors import (
    ITEM_LINK_SELECTOR as ITEM_LINK_SELECTOR,
)


def _coursera_url(href: str) -> str | None:
    """Return a canonical Coursera URL for a relative or absolute Coursera link."""
    parsed = urlsplit(urljoin("https://www.coursera.org", href))
    if parsed.scheme != "https" or parsed.hostname not in {"coursera.org", "www.coursera.org"}:
        return None
    return urlunsplit(("https", parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _collect_dom_items_or_map(
    page: Page, selector: str
) -> tuple[list[dict[str, object]] | None, dict[str, bool]]:
    """Collect module links + SVG green-check states in a single JS call when possible."""
    if not hasattr(page, "evaluate"):
        return None, {}
    js = r"""(sel) => {
        const isGreenRgb = (val) => {
            if (!val) return false;
            const m = /rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(val);
            if (!m) return false;
            const r = Number(m[1]), g = Number(m[2]), b = Number(m[3]);
            return g >= 90 && g > r + 35 && g > b + 35;
        };
        const completedTextRe = /^\s*completed\b|,\s*completed\b|\(completed\)/i;
        const testidRe = /(?:^|[-_])(completed|checkmark|check-circle|success)(?:$|[-_])/i;
        const notDoneRe = /incomplete|uncheck|checkbox/i;
        const items = [];
        const links = document.querySelectorAll(sel);
        for (const a of links) {
            const href = a.getAttribute('href') || '';
            if (!href) continue;
            const container = a.closest('li') || a.parentElement || a;
            let completed = false;
            for (const svg of container.querySelectorAll('svg')) {
                const svgStyle = window.getComputedStyle(svg);
                if (isGreenRgb(svgStyle.color) || isGreenRgb(svgStyle.fill)) {
                    completed = true;
                    break;
                }
                for (const p of svg.querySelectorAll('path')) {
                    const pStyle = window.getComputedStyle(p);
                    const d = p.getAttribute('d') || '';
                    if (isGreenRgb(pStyle.fill) || d.startsWith('M8.938 10.875l-1.25-1.23')) {
                        completed = true;
                        break;
                    }
                }
                if (completed) break;
            }
            if (!completed) {
                for (const el of container.querySelectorAll('[data-testid], [aria-label], title')) {
                    const tid = el.getAttribute('data-testid') || '';
                    if (tid && !tid.includes('WeekSingleItemDisplay') && !notDoneRe.test(tid) && testidRe.test(tid)) {
                        completed = true;
                        break;
                    }
                    const aria = el.getAttribute('aria-label') || '';
                    const txt = (el.tagName && el.tagName.toLowerCase() === 'title') ? (el.textContent || '') : '';
                    if ((aria && completedTextRe.test(aria)) || (txt && completedTextRe.test(txt))) {
                        completed = true;
                        break;
                    }
                }
            }
            items.push({
                href,
                text: (a.innerText || ''),
                aria: (a.getAttribute('aria-label') || ''),
                completed,
            });
        }
        return items;
    }"""
    try:
        raw = page.evaluate(js, selector)
    except Exception:
        return None, {}
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)], {}
    if isinstance(raw, dict):
        result: dict[str, bool] = {}
        for raw_href, val in raw.items():
            if isinstance(raw_href, str):
                canonical = _coursera_url(raw_href)
                if canonical:
                    result[canonical] = result.get(canonical, False) or bool(val)
        return None, result
    return None, {}


def _build_lesson_from_fields(
    href: str,
    raw_text: str,
    aria_label: str,
    pre_completed: bool,
    course_path: str,
    seen: set[str],
) -> DiscoveredLesson | None:
    if not href:
        return None
    full_url = _coursera_url(href)
    if not full_url:
        return None
    target_slug = _extract_course_slug(course_path)
    full_slug = _extract_course_slug(full_url)
    if not (
        urlsplit(full_url).path.startswith(f"{course_path}/")
        or (target_slug and full_slug and full_slug.lower() == target_slug.lower())
    ):
        return None
    if full_url in seen:
        return None
    seen.add(full_url)

    aria_clean = aria_label.strip()
    lines = [ln.strip() for ln in raw_text.strip().splitlines() if ln.strip()]
    is_completed = bool(pre_completed) or any(ln.lower() == "completed" for ln in lines)
    if not is_completed and aria_clean:
        aria_lower = aria_clean.lower()
        if (
            aria_lower == "completed"
            or aria_lower.startswith("completed ")
            or aria_lower.startswith("completed:")
            or aria_lower.startswith("completed,")
            or ", completed" in aria_lower
            or "(completed)" in aria_lower
            or "completed." in aria_lower
        ):
            is_completed = True
    clean_lines = [ln for ln in lines if ln.lower() != "completed"]
    if not clean_lines and lines:
        clean_lines = lines
    title = clean_lines[0] if clean_lines else (aria_clean or "Untitled Lesson")
    if title.lower().startswith("completed") and len(title) > 9:
        stripped = title[9:].lstrip(" :-\t")
        if stripped:
            is_completed = True
            title = stripped
    content_type = " ".join(clean_lines[1:]) if len(clean_lines) > 1 else ""
    return DiscoveredLesson(
        title=title,
        url=full_url,
        content_type=content_type,
        is_video=is_video_lesson(content_type, title, full_url),
        is_completed=is_completed,
    )


def _collect_dom_completion_map(page: Page, selector: str) -> dict[str, bool]:
    """Inspect live DOM SVG checkmarks and completion attributes for discovered items."""
    items, fallback_map = _collect_dom_items_or_map(page, selector)
    if items is None:
        return fallback_map
    result: dict[str, bool] = {}
    for entry in items:
        raw_href = entry.get("href")
        if not isinstance(raw_href, str):
            continue
        canonical = _coursera_url(raw_href)
        if canonical:
            result[canonical] = result.get(canonical, False) or bool(entry.get("completed"))
    return result


@dataclass
class DiscoveredLesson:
    title: str
    url: str
    content_type: str
    is_video: bool
    is_completed: bool = False


@dataclass
class DiscoveredModule:
    name: str
    lessons: list[DiscoveredLesson] = field(default_factory=list)


@dataclass
class DiscoveredCourse:
    title: str
    url: str
    is_completed: bool = False
    specialization_title: str = ""


GOOGLE_IT_SUPPORT_COURSES = (
    DiscoveredCourse(
        "Technical Support Fundamentals",
        "https://www.coursera.org/learn/technical-support-fundamentals/home/welcome",
    ),
    DiscoveredCourse(
        "The Bits and Bytes of Computer Networking",
        "https://www.coursera.org/learn/computer-networking/home/welcome",
    ),
    DiscoveredCourse(
        "Operating Systems and You: Becoming a Power User",
        "https://www.coursera.org/learn/os-power-user/home/welcome",
    ),
    DiscoveredCourse(
        "System Administration and IT Infrastructure Services",
        "https://www.coursera.org/learn/system-administration-it-infrastructure-services/home/welcome",
    ),
    DiscoveredCourse(
        "IT Security: Defense against the digital dark arts",
        "https://www.coursera.org/learn/it-security/home/welcome",
    ),
    DiscoveredCourse(
        "Accelerate Your Job Search with AI",
        "https://www.coursera.org/learn/accelerate-your-job-search-with-ai/home/welcome",
    ),
)
_GOOGLE_IT_SUPPORT_SLUGS = {
    urlsplit(course.url).path.split("/")[2].lower()
    for course in GOOGLE_IT_SUPPORT_COURSES
}


def is_google_it_support_course(course: DiscoveredCourse) -> bool:
    """Return whether a discovered course is one of the six configured Google courses."""
    slug = _extract_course_slug(course.url)
    return bool(slug and slug.lower() in _GOOGLE_IT_SUPPORT_SLUGS)


def _extract_portal_prefix(url: str) -> str:
    """Return '/programs/<prog>' or '/organizations/<org>' prefix for a Coursera URL, else ''."""
    full_url = _coursera_url(url)
    if not full_url:
        return ""
    parts = [p for p in urlsplit(full_url).path.split("/") if p]
    if len(parts) >= 2 and parts[0].lower() in {"programs", "organizations"}:
        return f"/{parts[0].lower()}/{parts[1]}"
    return ""


def _build_course_home_url(href_or_url: str, fallback_prefix: str = "") -> str | None:
    """Return canonical Coursera course classroom welcome URL.

    Coursera course classrooms (/learn/<slug>/home/welcome and /home/module/N) live at
    the root /learn/<slug> path; prepending /organizations/<org> produces a 404 'Sorry' page.
    """
    slug = _extract_course_slug(href_or_url)
    if not slug:
        return None
    return f"https://www.coursera.org/learn/{slug}/home/welcome"


def _extract_course_slug(url: str) -> str | None:
    """Extract course slug from '/learn/<slug>', '/organizations/<org>/learn/<slug>', or '/programs/<prog>/learn/<slug>'."""
    full_url = _coursera_url(url)
    if not full_url:
        return None
    parts = [p for p in urlsplit(full_url).path.split("/") if p]
    if len(parts) >= 2 and parts[0].lower() == "learn":
        return parts[1]
    if (
        len(parts) >= 4
        and parts[0].lower() in {"organizations", "programs"}
        and parts[2].lower() == "learn"
    ):
        return parts[3]
    return None


_PAYMENT_BLOCK_TERMS = (
    "credit card",
    "debit card",
    "card number",
    "payment method",
    "billing",
    "checkout",
    "paypal",
    "pay now",
    "purchase",
    "free trial",
    "per month",
    "/month",
    "per year",
    "/year",
    "subscribe",
    "buy now",
    "upgrade to",
    "$",
)

_HARD_PAYMENT_BLOCK_TERMS = (
    "credit card",
    "debit card",
    "card number",
    "payment method",
    "billing",
    "checkout",
    "paypal",
    "pay now",
)

_PAYMENT_CURRENCY_RE = re.compile(r"\b(?:usd|pkr|eur)\b", re.IGNORECASE)
_FREE_ENROLL_CTA_RE = re.compile(
    r"\b(?:enroll for free|join for free|go to course|start learning|audit(?:\s+the)?\s+course|sponsored|no cost|free enrollment)\b",
    re.IGNORECASE,
)

_PAYMENT_URL_SEGMENTS = ("/checkout", "/payments", "/cart", "/subscribe", "/courseraplus")


def _has_payment_signal(text: str) -> bool:
    """Return True if button, dialog, or page text indicates paid checkout or paid trial."""
    lower = (text or "").lower()
    return any(term in lower for term in _PAYMENT_BLOCK_TERMS) or bool(_PAYMENT_CURRENCY_RE.search(lower))


def _modal_has_safe_free_enroll(modal: object, modal_text: str, confirm_text: str) -> bool:
    """
    Allow confirmation only when no payment/card/paid-trial CTA or paid radio option
    would be confirmed. Tolerates Coursera Plus promotional copy beside a clear
    free/sponsored action button.
    """
    if _has_payment_signal(confirm_text):
        return False
    modal_lower = (modal_text or "").lower()
    if any(term in modal_lower for term in _HARD_PAYMENT_BLOCK_TERMS):
        return False
    if not _has_payment_signal(modal_text):
        return True

    if hasattr(modal, "evaluate"):
        try:
            radio_info = modal.evaluate(
                """(el) => {
                    const radios = Array.from(el.querySelectorAll("input[type='radio'], [role='radio']"));
                    if (radios.length === 0) return { hasRadios: false, hasSelected: false, selectedText: '' };
                    const checked = radios.find(
                        (r) => r.checked || r.getAttribute('aria-checked') === 'true'
                    );
                    if (!checked) return { hasRadios: true, hasSelected: false, selectedText: '' };
                    const box = checked.closest("label, [role='radio'], li, div") || checked.parentElement;
                    return {
                        hasRadios: true,
                        hasSelected: true,
                        selectedText: box ? (box.innerText || box.textContent || '') : '',
                    };
                }"""
            )
            if isinstance(radio_info, dict) and radio_info.get("hasRadios"):
                if not radio_info.get("hasSelected"):
                    return False
                selected_text = str(radio_info.get("selectedText") or "")
                return not _has_payment_signal(selected_text)
        except Exception:
            pass

    return bool(
        _FREE_ENROLL_CTA_RE.search(confirm_text or "")
        or _FREE_ENROLL_CTA_RE.search(modal_text or "")
    )


def _collect_my_learning_completed_slugs(page: Page) -> set[str]:
    """Detect courses already showing 100% completion or 'View certificate' on My Learning."""
    if not hasattr(page, "evaluate"):
        return set()
    js = r"""() => {
        const doneRe = /\b100%\s*complete\b|\b(?:view|share|get|download|earned)\s+certificate\b|\bcourse\s+completed\b|\bgrade\s+achieved\b|\breview\s+course\b|[•·|]\s*complete\b|^\s*completed\s*$/im;
        const slugOf = (href) => {
            const m = /\/learn\/([^/?#]+)/i.exec(href || '');
            return m ? m[1].toLowerCase() : '';
        };
        const out = [];
        for (const a of document.querySelectorAll("a[href*='/learn/']")) {
            const href = a.getAttribute('href') || '';
            const mySlug = slugOf(href);
            if (!mySlug) continue;
            let box = a.parentElement;
            let isDone = false;
            for (let i = 0; i < 8 && box; i++) {
                const distinctSlugs = new Set();
                for (const link of box.querySelectorAll("a[href*='/learn/']")) {
                    const s = slugOf(link.getAttribute('href') || '');
                    if (s) distinctSlugs.add(s);
                }
                if (distinctSlugs.size > 1) break;
                const txt = box.innerText || '';
                if (doneRe.test(txt)) {
                    isDone = true;
                    break;
                }
                if (/\b\d{1,2}%\s*complete\b|\bnot started\b/i.test(txt)) break;
                box = box.parentElement;
            }
            if (isDone) out.push(href);
        }
        return out;
    }"""
    try:
        raw_hrefs = page.evaluate(js)
    except Exception:
        return set()
    if not isinstance(raw_hrefs, list):
        return set()
    completed: set[str] = set()
    for href in raw_hrefs:
        if isinstance(href, str):
            slug = _extract_course_slug(href)
            if slug:
                completed.add(slug.lower())
    return completed


_LAST_MY_LEARNING_SPECS: dict[int, list[str]] = {}


def _remember_my_learning_specs(page: Page, specs: list[str]) -> None:
    """Cache multi-page specialization URLs collected during My Learning pagination."""
    if len(_LAST_MY_LEARNING_SPECS) >= 16:
        _LAST_MY_LEARNING_SPECS.clear()
    _LAST_MY_LEARNING_SPECS[id(page)] = list(specs)


def _expand_my_learning_page_cards(page: Page) -> None:
    """Expand 'Show more' / 'Load more' / 'Show all courses' buttons on the current My Learning page."""
    if not hasattr(page, "evaluate"):
        return
    for _ in range(6):
        try:
            clicked = page.evaluate(
                r"""() => {
                    window.scrollTo(0, document.body.scrollHeight);
                    const btns = Array.from(document.querySelectorAll('button'));
                    for (const b of btns) {
                        if (b.closest("nav[aria-label*='pagination' i], [data-testid*='pagination' i], [class*='pagination' i]")) {
                            continue;
                        }
                        const txt = (b.innerText || '').trim().toLowerCase();
                        if (
                            b.offsetParent !== null &&
                            !b.disabled &&
                            (/^show\s+(\d+\s+)?more\b/i.test(txt) ||
                             /^load\s+(\d+\s+)?more\b/i.test(txt) ||
                             /^see\s+more\b/i.test(txt) ||
                             /^(?:show|view|see)\s+all(?:\s+\d+)?\s+courses\b/i.test(txt))
                        ) {
                            b.click();
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            if clicked is not True:
                break
            page.wait_for_timeout(900)
        except Exception:
            break


def _my_learning_page_signature(page: Page) -> tuple[str, ...]:
    """Return an ordered signature of enrolled course and specialization slugs visible on the current page."""
    if not hasattr(page, "evaluate"):
        return ()
    js = r"""() => {
        const root = document.querySelector('main, [role="main"]') || document.body;
        if (!root) return [];
        const excludeSel = [
            'nav', 'header', 'footer', 'aside',
            "[data-testid*='recommend' i]", "[class*='recommend' i]", "[aria-label*='Recommended' i]",
            "[data-testid*='promo' i]", "[class*='promo' i]",
            "[class*='upsell' i]", "[data-testid*='upsell' i]"
        ].join(', ');
        const badHeadingRe = /\brecommended\b|\byou might (?:also )?like\b|\btop picks\b/i;
        const seen = [];
        const pushUnique = (val) => { if (val && !seen.includes(val)) seen.push(val); };
        for (const a of root.querySelectorAll(
            "a[href*='/learn/'], a[href*='/specializations/'], a[href*='/professional-certificates/']"
        )) {
            if (a.closest(excludeSel)) continue;
            const sec = a.closest('section, [role="region"]');
            if (sec) {
                const h = sec.querySelector('h2, h3');
                if (h && badHeadingRe.test(h.innerText || '')) continue;
            }
            const href = a.getAttribute('href') || '';
            const m = /\/(learn|specializations|professional-certificates)\/([^/?#]+)/i.exec(href);
            if (m) pushUnique(m[1].toLowerCase() + ':' + m[2].toLowerCase());
        }
        return seen;
    }"""
    try:
        raw = page.evaluate(js)
    except Exception:
        return ()
    if not isinstance(raw, list):
        return ()
    return tuple(str(x) for x in raw if isinstance(x, str) and x)


def _collect_main_page_specializations(page: Page) -> list[str]:
    """Collect Specialization / Professional Certificate URLs from My Learning main content (excluding upsells)."""
    if hasattr(page, "evaluate"):
        try:
            raw_hrefs = page.evaluate(
                r"""() => {
                    const main = document.querySelector('main, [role="main"]');
                    if (!main) return null;
                    const excludeSel = [
                        'nav', 'header', 'footer', 'aside',
                        "[data-testid*='recommend' i]", "[class*='recommend' i]", "[aria-label*='Recommended' i]",
                        "[data-testid*='promo' i]", "[class*='promo' i]",
                        "[class*='upsell' i]", "[data-testid*='upsell' i]"
                    ].join(', ');
                    const badHeadingRe = /\brecommended\b|\byou might (?:also )?like\b|\btop picks\b/i;
                    const out = [];
                    for (const a of main.querySelectorAll(
                        "a[href*='/specializations/'], a[href*='/professional-certificates/']"
                    )) {
                        if (a.closest(excludeSel)) continue;
                        const sec = a.closest('section, [role="region"]');
                        if (sec) {
                            const h = sec.querySelector('h2, h3');
                            if (h && badHeadingRe.test(h.innerText || '')) continue;
                        }
                        out.push(a.getAttribute('href') || '');
                    }
                    return out;
                }"""
            )
            if isinstance(raw_hrefs, list):
                specs: list[str] = []
                seen: set[str] = set()
                for href in raw_hrefs:
                    if not isinstance(href, str):
                        continue
                    full_url = _canonical_spec_url(href)
                    if full_url and full_url.lower() not in seen:
                        seen.add(full_url.lower())
                        specs.append(full_url)
                return specs
        except Exception:
            pass
    return discover_page_specializations(page)


def _wait_for_my_learning_page_transition(
    page: Page, prev_sig: tuple[str, ...], max_steps: int = 22
) -> bool:
    """Wait until My Learning renders a new page's course/specialization cards after pagination."""
    if not hasattr(page, "evaluate"):
        return False
    for _ in range(max_steps):
        page.wait_for_timeout(400)
        try:
            busy = page.evaluate(
                r"""() => Boolean(
                    document.querySelector(
                        "main [aria-busy='true'], [role='main'] [aria-busy='true'], " +
                        "main [data-testid*='skeleton' i], main [class*='skeleton' i]"
                    )
                )"""
            )
        except Exception:
            busy = False
        cur_sig = _my_learning_page_signature(page)
        if cur_sig and cur_sig != prev_sig and not busy:
            page.wait_for_timeout(250)
            return True
    cur_sig = _my_learning_page_signature(page)
    return bool(cur_sig and cur_sig != prev_sig)


def _advance_my_learning_next_page(
    page: Page,
    current_page_num: int,
    prev_sig: tuple[str, ...],
    tab_name: str,
    portal_prefix: str,
) -> bool:
    """Click the next page / '>' chevron on Coursera My Learning (with &page=N URL fallback)."""
    if not hasattr(page, "evaluate"):
        return False
    next_page_num = current_page_num + 1
    js = r"""(args) => {
        const curNum = Number(args.curNum || 1);
        const nextNum = Number(args.nextNum || 2);
        window.scrollTo(0, document.body.scrollHeight);

        const isVisible = (el) => Boolean(el && (el.offsetParent !== null || el.getClientRects().length > 0));
        const isDisabled = (el) => Boolean(
            !el ||
            el.disabled ||
            el.getAttribute('aria-disabled') === 'true' ||
            el.getAttribute('data-disabled') === 'true' ||
            /\bdisabled\b/i.test(el.className || '')
        );
        const badContextSel = [
            'aside',
            "[class*='carousel' i]",
            "[data-testid*='carousel' i]",
            "[aria-roledescription*='carousel' i]",
            "[class*='calendar' i]",
            "[data-testid*='calendar' i]"
        ].join(', ');
        const badAriaRe = /\b(?:slide|carousel|item|lesson|video|module|course|month|week|goal)\b/i;

        // Locate pagination container(s): explicit pagination nav/testid/class, or row near "Results per page"
        const containers = [];
        const addContainer = (c) => { if (c && !containers.includes(c)) containers.push(c); };
        for (const c of document.querySelectorAll(
            "nav[aria-label*='pagination' i], [role='navigation'][aria-label*='pagination' i], " +
            "[data-testid*='pagination' i], [class*='pagination' i], [class*='Pagination']"
        )) {
            if (!c.closest(badContextSel) && isVisible(c)) addContainer(c);
        }
        for (const node of document.querySelectorAll('main span, main div, main label, main p, [role="main"] span, [role="main"] div')) {
            const t = (node.textContent || '').trim();
            if (/^results\s+per\s+page\b/i.test(t) && t.length < 40) {
                let p = node.parentElement;
                for (let i = 0; i < 5 && p; i++) {
                    if (p.querySelectorAll('button, a').length >= 3) {
                        addContainer(p);
                        break;
                    }
                    p = p.parentElement;
                }
            }
        }
        // Fallback: detect bottom numeric page-button bar (1, 2, 3...) inside main with <= 15 numeric buttons
        const mainRoot = document.querySelector('main, [role="main"]') || document.body;
        if (containers.length === 0 && mainRoot) {
            const oneBtns = Array.from(mainRoot.querySelectorAll('button, a')).filter(
                (el) => !el.closest(badContextSel) && isVisible(el) && (el.innerText || el.textContent || '').trim() === '1'
            );
            for (const b1 of oneBtns) {
                let p = b1.parentElement;
                for (let i = 0; i < 4 && p && p !== mainRoot; i++) {
                    const nums = Array.from(p.querySelectorAll('button, a'))
                        .map((x) => (x.innerText || x.textContent || '').trim())
                        .filter((s) => /^\d{1,3}$/.test(s))
                        .map(Number);
                    if (nums.includes(1) && nums.includes(2) && nums.length <= 15) {
                        addContainer(p);
                        break;
                    }
                    p = p.parentElement;
                }
            }
        }

        let maxPage = 0;
        for (const c of containers) {
            const controls = Array.from(c.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
            const numControls = [];
            for (const el of controls) {
                const txt = (el.innerText || el.textContent || '').trim();
                const aria = (el.getAttribute('aria-label') || '').trim();
                let n = /^\d{1,3}$/.test(txt) ? Number(txt) : 0;
                if (!n) {
                    const m = /^(?:go\s+to\s+)?page\s+(\d{1,3})\b/i.exec(aria);
                    if (m) n = Number(m[1]);
                }
                if (n > 0 && n <= 200) {
                    if (n > maxPage) maxPage = n;
                    numControls.push({ el, n });
                }
            }
            // 1. Exact button for nextPageNum (e.g. "2", "3", "4")
            const exact = numControls.find((item) => item.n === nextNum && !isDisabled(item.el));
            if (exact) {
                exact.el.scrollIntoView({ block: 'center' });
                exact.el.click();
                return { clicked: true, via: 'page_num', maxPage };
            }
            // 2. Explicit Next / Next Page button inside pagination container
            for (const el of controls) {
                if (isDisabled(el)) continue;
                const aria = (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '');
                const tid = (el.getAttribute('data-testid') || '') + ' ' + (el.getAttribute('data-e2e') || '');
                const txt = (el.innerText || el.textContent || '').trim();
                if (badAriaRe.test(aria)) continue;
                if (
                    /\bnext(?:\s+page)?\b|^go\s+to\s+next\s+page$/i.test(aria.trim()) ||
                    /pagination[-_]?next|next[-_]?page/i.test(tid) ||
                    /^next(?:\s*[>›»])?$/i.test(txt) ||
                    txt === '>' || txt === '›' || txt === '»'
                ) {
                    el.scrollIntoView({ block: 'center' });
                    el.click();
                    return { clicked: true, via: 'next_btn', maxPage };
                }
            }
            // 3. Icon-only trailing '>' chevron button right after the last page-number button
            if (numControls.length > 0 && (maxPage === 0 || curNum < maxPage)) {
                const lastNumEl = numControls[numControls.length - 1].el;
                const lastIdx = controls.indexOf(lastNumEl);
                if (lastIdx >= 0 && lastIdx + 1 < controls.length) {
                    const trailing = controls[lastIdx + 1];
                    const tAria = (trailing.getAttribute('aria-label') || '').toLowerCase();
                    if (!isDisabled(trailing) && !/prev|first|back/.test(tAria) && !badAriaRe.test(tAria)) {
                        trailing.scrollIntoView({ block: 'center' });
                        trailing.click();
                        return { clicked: true, via: 'trailing_chevron', maxPage };
                    }
                }
            }
        }

        // Global fallback for explicit "Next Page" / "Go to next page" aria-label anywhere in main
        if (mainRoot) {
            for (const el of mainRoot.querySelectorAll('button, a, [role="button"]')) {
                if (el.closest(badContextSel) || !isVisible(el) || isDisabled(el)) continue;
                const aria = ((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '')).trim();
                if (/\bnext\s+page\b|^go\s+to\s+next\s+page$/i.test(aria)) {
                    el.scrollIntoView({ block: 'center' });
                    el.click();
                    return { clicked: true, via: 'global_next_page', maxPage };
                }
            }
        }
        return { clicked: false, via: 'none', maxPage };
    }"""
    try:
        res = page.evaluate(js, {"curNum": current_page_num, "nextNum": next_page_num})
    except Exception:
        return False
    if not isinstance(res, dict):
        return False

    clicked = bool(res.get("clicked"))
    max_page = int(res.get("maxPage") or 0)
    if clicked and _wait_for_my_learning_page_transition(page, prev_sig):
        return True

    # URL &page=N fallback if pagination numbers confirm more pages exist
    if max_page >= next_page_num and hasattr(page, "goto"):
        active_prefix = _extract_portal_prefix(getattr(page, "url", "") or "") or portal_prefix
        target_url = (
            f"https://www.coursera.org{active_prefix}/my-learning"
            f"?myLearningTab={tab_name}&page={next_page_num}"
        )
        try:
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            if hasattr(page, "locator"):
                try:
                    page.locator(MY_LEARNING_CARD_LINK_SELECTOR).first.wait_for(
                        state="attached", timeout=12000
                    )
                except Exception:
                    pass
            cur_sig = _my_learning_page_signature(page)
            if cur_sig and cur_sig != prev_sig:
                return True
        except Exception:
            return False
    return False


def collect_completed_tab_courses(page: Page, max_pages: int = 25) -> list[DiscoveredCourse]:
    """Read Coursera My Learning COMPLETED tab across all pages so finished courses get cached in SQLite."""
    if not hasattr(page, "evaluate") or not hasattr(page, "goto"):
        return []
    cur_url = getattr(page, "url", "") or ""
    portal_prefix = _extract_portal_prefix(cur_url)
    try:
        page.goto(
            f"https://www.coursera.org{portal_prefix}/my-learning?myLearningTab=COMPLETED",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        try:
            page.locator(COURSE_LINK_SELECTOR).first.wait_for(state="attached", timeout=8000)
        except Exception:
            return []
    except Exception:
        return []

    done_courses: list[DiscoveredCourse] = []
    seen: set[str] = set()
    visited_sigs: set[tuple[str, ...]] = set()
    active_prefix = _extract_portal_prefix(getattr(page, "url", "") or "") or portal_prefix

    for page_num in range(1, max(1, max_pages) + 1):
        _expand_my_learning_page_cards(page)
        cur_sig = _my_learning_page_signature(page)
        if page_num > 1 and cur_sig and cur_sig in visited_sigs:
            break
        if cur_sig:
            visited_sigs.add(cur_sig)
        try:
            entries = page.evaluate(
                r"""() => {
                    const root = document.querySelector('main, [role="main"]') || document.body;
                    const out = [];
                    for (const a of root.querySelectorAll("a[href*='/learn/']")) {
                        const box = a.closest('section, aside, [data-testid], [aria-label]');
                        if (box && /recommend|suggested|for you|explore|popular|trending/i.test(
                            (box.getAttribute('data-testid') || '') + ' ' + (box.getAttribute('aria-label') || '')
                        )) continue;
                        out.push([a.getAttribute('href') || '', (a.innerText || '').trim(), a.getAttribute('aria-label') || '']);
                    }
                    return out;
                }"""
            )
        except Exception:
            entries = []
        if isinstance(entries, list):
            for item in entries:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                href = str(item[0] or "")
                text = str(item[1] or item[2] or "").strip()
                slug = _extract_course_slug(href)
                if not slug or slug.lower() in seen:
                    continue
                course_home = _build_course_home_url(href, fallback_prefix=active_prefix)
                if not course_home:
                    continue
                seen.add(slug.lower())
                lines = [
                    ln.strip()
                    for ln in text.splitlines()
                    if ln.strip() and ln.strip().lower() != "completed"
                ]
                title = lines[0] if lines else slug
                done_courses.append(DiscoveredCourse(title=title, url=course_home, is_completed=True))
        if not _advance_my_learning_next_page(
            page, page_num, cur_sig, "COMPLETED", active_prefix
        ):
            break
    return done_courses


def _wait_for_module_icons(page: Page, max_ms: int = 1200) -> None:
    """Poll briefly for module SVG status icons to paint instead of sleeping blindly."""
    if not hasattr(page, "evaluate"):
        return
    steps = max(1, max_ms // 200)
    for _ in range(steps):
        try:
            if page.evaluate("() => document.querySelectorAll('li svg').length > 0"):
                return
        except Exception:
            return
        page.wait_for_timeout(200)


def discover_enrolled_courses(page: Page, max_pages: int = 30) -> list[DiscoveredCourse]:
    """Discover in-progress enrolled courses across all paginated My Learning pages (consumer & HEC/org portals)."""
    cur_url = getattr(page, "url", "") or ""
    cur_url_lower = cur_url.lower()
    portal_prefix = _extract_portal_prefix(cur_url)
    has_non_first_page = bool(re.search(r"(?:^|[?&])page=(?!1(?:&|$))\d+", cur_url_lower))
    on_portal_in_progress = (
        bool(portal_prefix)
        and "my-learning" in cur_url_lower
        and "completed" not in cur_url_lower
        and not has_non_first_page
    )
    if not (on_portal_in_progress and "mylearningtab=in_progress" in cur_url_lower):
        page.goto(
            f"https://www.coursera.org{portal_prefix}/my-learning?myLearningTab=IN_PROGRESS",
            wait_until="domcontentloaded",
        )
    course_links = page.locator(COURSE_LINK_SELECTOR)
    found_links = False
    try:
        course_links.first.wait_for(state="attached", timeout=20000)
        found_links = True
    except PlaywrightTimeoutError:
        # Blank/stalled IN_PROGRESS view on slow connections: reload once, then fall back to /my-learning.
        if hasattr(page, "reload"):
            try:
                page.reload(wait_until="domcontentloaded", timeout=45000)
                course_links.first.wait_for(state="attached", timeout=25000)
                found_links = True
            except Exception:
                pass
            if not found_links:
                try:
                    active_prefix = (
                        _extract_portal_prefix(getattr(page, "url", "") or "") or portal_prefix
                    )
                    page.goto(
                        f"https://www.coursera.org{active_prefix}/my-learning",
                        wait_until="domcontentloaded",
                    )
                    course_links.first.wait_for(state="attached", timeout=25000)
                    found_links = True
                except Exception:
                    pass
        if not found_links and hasattr(page, "evaluate"):
            try:
                if _collect_main_page_specializations(page):
                    found_links = True
            except Exception:
                pass
    if not found_links:
        _remember_my_learning_specs(page, [])
        return []

    portal_prefix = _extract_portal_prefix(getattr(page, "url", "") or "") or portal_prefix
    courses: list[DiscoveredCourse] = []
    seen_urls: set[str] = set()
    all_specs: list[str] = []
    seen_specs: set[str] = set()
    visited_sigs: set[tuple[str, ...]] = set()

    for page_num in range(1, max(1, max_pages) + 1):
        _expand_my_learning_page_cards(page)
        cur_sig = _my_learning_page_signature(page)
        if page_num > 1 and cur_sig and cur_sig in visited_sigs:
            break
        if cur_sig:
            visited_sigs.add(cur_sig)

        completed_slugs = _collect_my_learning_completed_slugs(page)
        for spec_url in _collect_main_page_specializations(page):
            if spec_url.lower() not in seen_specs:
                seen_specs.add(spec_url.lower())
                all_specs.append(spec_url)

        link_entries: list[tuple[str, str, str]] | None = None
        if hasattr(page, "evaluate"):
            try:
                has_main = page.evaluate(
                    "() => Boolean(document.querySelector('main, [role=\"main\"]'))"
                )
                if has_main is True:
                    try:
                        page.locator(MY_LEARNING_MAIN_COURSE_LINK_SELECTOR).first.wait_for(
                            state="attached", timeout=4000
                        )
                    except Exception:
                        pass
                    raw_entries = page.evaluate(
                        r"""() => {
                            const main = document.querySelector('main, [role="main"]');
                            if (!main) return null;
                            const excludeSel = [
                                'nav', 'header', 'footer', 'aside',
                                "[data-testid*='recommend' i]",
                                "[class*='recommend' i]",
                                "[aria-label*='Recommended' i]",
                                "[data-testid*='promo' i]",
                                "[class*='promo' i]",
                                "[class*='upsell' i]",
                                "[data-testid*='upsell' i]",
                                "[class*='carousel' i]",
                                "[data-testid*='carousel' i]"
                            ].join(', ');
                            const badHeadingRe = /\brecommended\b|\byou might (?:also )?like\b|\btop picks\b/i;
                            const out = [];
                            for (const a of main.querySelectorAll("a[href*='/learn/']")) {
                                if (a.closest(excludeSel)) continue;
                                const sec = a.closest('section, [role="region"]');
                                if (sec) {
                                    const h = sec.querySelector('h2, h3');
                                    if (h && badHeadingRe.test(h.innerText || '')) continue;
                                }
                                out.push({
                                    href: a.getAttribute('href') || '',
                                    text: a.innerText || '',
                                    aria: a.getAttribute('aria-label') || '',
                                });
                            }
                            return out;
                        }"""
                    )
                    if isinstance(raw_entries, list):
                        link_entries = [
                            (
                                str(item.get("href") or ""),
                                str(item.get("text") or ""),
                                str(item.get("aria") or ""),
                            )
                            for item in raw_entries
                            if isinstance(item, dict)
                        ]
            except Exception:
                link_entries = None

        if link_entries is None:
            link_entries = []
            current_course_links = page.locator(COURSE_LINK_SELECTOR) if page_num > 1 else course_links
            for link in current_course_links.all():
                try:
                    link_entries.append(
                        (
                            link.get_attribute("href") or "",
                            link.inner_text() or "",
                            link.get_attribute("aria-label") or "",
                        )
                    )
                except Exception:
                    continue

        for raw_href, raw_text, raw_aria in link_entries:
            try:
                href = raw_href or ""
                text = (raw_text or raw_aria or "").strip()
                if not href or not text or len(text) < 3:
                    continue
                slug = _extract_course_slug(href)
                if not slug:
                    continue
                course_home = _build_course_home_url(href, fallback_prefix=portal_prefix)
                if not course_home:
                    continue
                if slug.lower() in seen_urls:
                    continue
                seen_urls.add(slug.lower())
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                title = lines[0] if lines else text
                courses.append(
                    DiscoveredCourse(
                        title=title,
                        url=course_home,
                        is_completed=slug.lower() in completed_slugs,
                    )
                )
            except Exception:
                continue

        if not _advance_my_learning_next_page(
            page, page_num, cur_sig, "IN_PROGRESS", portal_prefix
        ):
            break

    _remember_my_learning_specs(page, all_specs)
    return courses


def _canonical_spec_url(href: str) -> str | None:
    """Return canonical root URL for a Coursera Specialization or Professional Certificate."""
    full_url = _coursera_url(href)
    if not full_url:
        return None
    prefix = _extract_portal_prefix(full_url)
    parts = [p for p in urlsplit(full_url).path.split("/") if p]
    for idx, segment in enumerate(parts):
        lowered = segment.lower()
        if lowered in {"specializations", "professional-certificates"} and idx + 1 < len(parts):
            return f"https://www.coursera.org{prefix}/{lowered}/{parts[idx + 1]}"
    return None


def discover_page_specializations(page: Page) -> list[str]:
    """Discover Specialization / Professional Certificate links visible on the current page."""
    if not hasattr(page, "locator"):
        return []
    specs: list[str] = []
    seen: set[str] = set()
    try:
        links = page.locator(SPECIALIZATION_LINK_SELECTOR).all()
    except Exception:
        return []
    for link in links:
        try:
            href = link.get_attribute("href") or ""
            full_url = _canonical_spec_url(href)
            if not full_url:
                continue
            norm = full_url.lower()
            if norm not in seen:
                seen.add(norm)
                specs.append(full_url)
        except Exception:
            continue
    return specs


def discover_my_learning_specializations(page: Page) -> list[str]:
    """Discover Specialization / Professional Certificate links across all scanned My Learning pages."""
    cached = _LAST_MY_LEARNING_SPECS.get(id(page))
    cur_url = (getattr(page, "url", "") or "").lower()
    if cached is not None:
        merged = list(cached)
        seen = {u.lower() for u in merged}
        if "mylearningtab=completed" not in cur_url:
            for u in _collect_main_page_specializations(page):
                if u.lower() not in seen:
                    seen.add(u.lower())
                    merged.append(u)
        return merged
    return _collect_main_page_specializations(page)


def discover_specialization_courses(page: Page, spec_url: str) -> list[DiscoveredCourse]:
    """Open a Coursera Specialization or Certificate page and list all constituent courses."""
    canonical = _canonical_spec_url(spec_url) or _coursera_url(spec_url)
    if not canonical:
        return []
    spec_prefix = _extract_portal_prefix(spec_url) or _extract_portal_prefix(canonical)
    page.goto(canonical, wait_until="domcontentloaded", timeout=45000)
    try:
        page.locator(COURSE_LINK_SELECTOR).first.wait_for(state="attached", timeout=15000)
    except Exception:
        return []

    for _ in range(3):
        try:
            expand_btn = page.locator(SPEC_EXPAND_BUTTON_SELECTOR).first
            if expand_btn.count() == 0:
                break
            expand_btn.click(timeout=2500)
            page.wait_for_timeout(400)
        except Exception:
            break

    try:
        links = page.locator(SPEC_SCOPED_COURSE_LINK_SELECTOR).all()
    except Exception:
        links = []
    if not links:
        links = page.locator(COURSE_LINK_SELECTOR).all()

    courses: list[DiscoveredCourse] = []
    seen: set[str] = set()
    spec_parts = [p for p in urlsplit(spec_url).path.split("/") if p]
    spec_title = spec_parts[-1].replace("-", " ").title() if spec_parts else ""
    try:
        h1 = page.locator(PAGE_HEADING_SELECTOR).first
        if h1.count() > 0:
            h1_text = (h1.inner_text() or "").strip()
            if h1_text and len(h1_text) >= 3:
                h1_lines = [ln.strip() for ln in h1_text.splitlines() if ln.strip()]
                if h1_lines:
                    spec_title = h1_lines[0]
    except Exception:
        pass
    for link in links:
        try:
            href = link.get_attribute("href") or ""
            text = (link.inner_text() or link.get_attribute("aria-label") or "").strip()
            if not href or not text or len(text) < 3:
                continue
            slug = _extract_course_slug(href)
            if not slug or slug.lower() in seen:
                continue
            course_home = _build_course_home_url(href, fallback_prefix=spec_prefix)
            if not course_home:
                continue
            seen.add(slug.lower())
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            title = lines[0] if lines else text
            courses.append(
                DiscoveredCourse(
                    title=title,
                    url=course_home,
                    specialization_title=spec_title,
                )
            )
        except Exception:
            continue
    return courses


def ensure_free_course_enrolled(page: Page, course_url: str) -> tuple[bool, str]:
    """
    Enroll in a free or organization-sponsored Coursera course without ever
    confirming any payment, credit card, checkout, or paid trial option.
    """
    slug = _extract_course_slug(course_url)
    if not slug:
        return False, "Invalid Coursera course URL."

    prefix = _extract_portal_prefix(course_url)
    mod1_url = f"https://www.coursera.org{prefix}/learn/{slug}/home/module/1"
    page.goto(mod1_url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.locator(ENROLL_WAIT_SELECTOR).first.wait_for(state="attached", timeout=18000)
    except Exception:
        pass

    cur_url = (getattr(page, "url", "") or "").lower()
    if "/home/" in cur_url and page.locator(ENROLLED_CONTENT_LINK_SELECTOR).count() > 0:
        return True, "Already enrolled."

    go_btn = page.locator(GO_TO_COURSE_BUTTON_SELECTOR).first
    if go_btn.count() > 0:
        go_btn.click(timeout=5000)
        for _ in range(20):
            if "/home/" in (getattr(page, "url", "") or "").lower():
                return True, "Already enrolled."
            page.wait_for_timeout(500)

    enroll_btn = page.locator(ENROLL_BUTTON_SELECTOR).first
    if enroll_btn.count() == 0:
        return False, "No visible Enroll button found on course page."

    btn_text = (enroll_btn.inner_text() or "").strip()
    if _has_payment_signal(btn_text):
        return False, f"Skipped paid/trial Enroll option: {btn_text}"

    enroll_btn.click(timeout=8000)

    for _ in range(24):
        page.wait_for_timeout(500)
        cur_url = (getattr(page, "url", "") or "").lower()
        if any(seg in cur_url for seg in _PAYMENT_URL_SEGMENTS):
            return False, "Aborted auto-enroll: redirected to payment/checkout page."
        if "/home/" in cur_url or "/lecture/" in cur_url or "/supplement/" in cur_url:
            return True, "Auto-enrolled (free/sponsored)."

        modal = page.locator(DIALOG_MODAL_SELECTOR).first
        if modal.count() > 0:
            raw_modal_text = modal.inner_text()
            modal_text = (raw_modal_text if isinstance(raw_modal_text, str) else "").strip()
            if any(term in modal_text.lower() for term in _HARD_PAYMENT_BLOCK_TERMS):
                try:
                    if hasattr(page, "keyboard"):
                        page.keyboard.press("Escape")
                except Exception:
                    pass
                return False, "Skipped auto-enroll: payment or paid-trial modal detected."

            confirm_btn = modal.locator(MODAL_ENROLL_CONFIRM_SELECTOR).first
            if confirm_btn.count() == 0:
                if _has_payment_signal(modal_text):
                    try:
                        if hasattr(page, "keyboard"):
                            page.keyboard.press("Escape")
                    except Exception:
                        pass
                    return False, "Skipped auto-enroll: payment or paid-trial modal detected."
            else:
                raw_confirm_text = confirm_btn.inner_text()
                confirm_text = (raw_confirm_text if isinstance(raw_confirm_text, str) else "").strip()
                if not _modal_has_safe_free_enroll(modal, modal_text, confirm_text):
                    try:
                        if hasattr(page, "keyboard"):
                            page.keyboard.press("Escape")
                    except Exception:
                        pass
                    if _has_payment_signal(confirm_text):
                        return False, f"Skipped paid modal button: {confirm_text}"
                    return False, "Skipped auto-enroll: payment or paid-trial modal detected."
                confirm_btn.click(timeout=5000)
                page.wait_for_timeout(1500)

    page.goto(mod1_url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.locator(ENROLLED_CONTENT_LINK_SELECTOR).first.wait_for(
            state="attached", timeout=12000
        )
    except Exception:
        pass
    cur_url = (getattr(page, "url", "") or "").lower()
    if "/home/" in cur_url and page.locator(ENROLLED_CONTENT_LINK_SELECTOR).count() > 0:
        return True, "Auto-enrolled (free/sponsored)."
    return False, "Auto-enroll did not complete without payment."


def discover_course_modules(page: Page, course_url: str) -> list[DiscoveredModule]:
    """Open a course and discover its modules and video lessons in order."""
    canonical_course_url = _coursera_url(course_url)
    if not canonical_course_url:
        raise ValueError("Course URL must be an HTTPS Coursera course URL.")
    extracted_slug = _extract_course_slug(canonical_course_url)
    if extracted_slug and "/organizations/" in canonical_course_url.lower():
        base_learn = f"https://www.coursera.org/learn/{extracted_slug}"
    else:
        base_learn = canonical_course_url.split("/home/")[0]
    course_path = urlsplit(base_learn).path
    mod1_url = f"{base_learn}/home/module/1"
    page.goto(mod1_url, wait_until="domcontentloaded", timeout=60000)
    # Fast-exit (~1s instead of waiting 29s) when an unenrolled course redirects to its landing page
    cur_url = (getattr(page, "url", "") or "").lower()
    if cur_url and "/home/" not in cur_url and "/learn/" in cur_url:
        return []
    item_wait_selector = (
        MODULE_CONTENT_WAIT_SELECTOR if hasattr(page, "evaluate") else LECTURE_LINK_SELECTOR
    )
    try:
        page.locator(item_wait_selector).first.wait_for(state="attached", timeout=20000)
    except Exception:
        cur_after = (getattr(page, "url", "") or "").lower()
        if cur_after and "/home/" not in cur_after and "/learn/" in cur_after:
            return []
        page.wait_for_timeout(2000)
    _wait_for_module_icons(page)

    # Expand any collapsed Module/Week and nested topic/lesson accordion buttons in Coursera's sidebar/main UI
    # so Modules 2..N links and items become visible in the DOM.
    if hasattr(page, "evaluate"):
        try:
            expanded_any = page.evaluate(
                r"""() => {
                    let count = 0;
                    const scope = document.querySelectorAll(
                        "nav button[aria-expanded='false'], aside button[aria-expanded='false'], " +
                        "[role='navigation'] button[aria-expanded='false'], " +
                        "main button[aria-expanded='false'], [role='main'] button[aria-expanded='false']"
                    );
                    const modRe = /^(?:module|week)\s+\d+\b|\bmodule\s+\d+\b/i;
                    const topicRe = /\b(?:lesson|lessons|video|videos|reading|readings|item|items|part|topic|section|week|module)\b/i;
                    for (const b of scope) {
                        const txt = (b.innerText || b.getAttribute('aria-label') || '').trim();
                        const tid = (b.getAttribute('data-testid') || '').toLowerCase();
                        const inMain = Boolean(b.closest('main, [role="main"]'));
                        const isAccordion = tid.includes('accordion') || tid.includes('module') || tid.includes('week') || Boolean(b.closest("[data-testid*='accordion' i], [class*='accordion' i]"));
                        if (modRe.test(txt) || (inMain && (isAccordion || topicRe.test(txt)))) {
                            b.click();
                            count++;
                        }
                    }
                    return count;
                }"""
            )
            if (
                isinstance(expanded_any, (int, float))
                and not isinstance(expanded_any, bool)
                and expanded_any > 0
            ):
                page.wait_for_timeout(1200)
                _wait_for_module_icons(page)
        except Exception:
            pass

    # Collect all module/week URLs
    week_links = page.locator(MODULE_WEEK_LINK_SELECTOR).all()
    week_urls: list[tuple[str, str]] = []
    seen_weeks: set[str] = set()
    for wl in week_links:
        try:
            href = wl.get_attribute("href") or ""
            if not href:
                continue
            full = _coursera_url(href)
            target_slug = _extract_course_slug(course_path)
            full_slug = _extract_course_slug(full or "")
            if not full or not (
                f"{course_path.lower()}/home/" in urlsplit(full).path.lower()
                or (
                    target_slug
                    and full_slug
                    and full_slug.lower() == target_slug.lower()
                    and "/home/" in urlsplit(full).path.lower()
                )
            ):
                continue
            if full not in seen_weeks:
                seen_weeks.add(full)
                raw_lines = [ln.strip() for ln in (wl.inner_text() or "").splitlines() if ln.strip()]
                name = raw_lines[0] if raw_lines else f"Module {len(week_urls) + 1}"
                week_urls.append((name, full))
        except Exception:
            continue

    if not week_urls:
        week_urls = [("Module 1", page.url.split("?")[0].rstrip("/"))]

    # Coursera's newer sidebar renders Modules 2..N as accordion buttons instead of <a href="/home/module/N">.
    detected_nums: list[int] = []
    if hasattr(page, "evaluate"):
        try:
            raw_nums = page.evaluate(
                """() => {
                    const nums = new Set();
                    const re = /^(?:module|week)\\s+(\\d+)\\b/i;
                    const roots = document.querySelectorAll("nav, aside, [role='navigation'], main, [role='main']");
                    for (const root of roots) {
                        for (const el of root.querySelectorAll('a, button, h2, h3, h4, span, div')) {
                            const txt = (el.innerText || '').trim();
                            if (!txt || txt.length > 80) continue;
                            const firstLine = txt.split('\\n')[0].trim();
                            const m = re.exec(firstLine);
                            if (m) {
                                const n = parseInt(m[1], 10);
                                if (n >= 1 && n <= 20) nums.add(n);
                            }
                        }
                    }
                    return Array.from(nums).sort((a, b) => a - b);
                }"""
            )
            if isinstance(raw_nums, list):
                detected_nums = [
                    n
                    for n in raw_nums
                    if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20
                ]
        except Exception:
            detected_nums = []

    if len(week_urls) <= 1 and len(detected_nums) > 1:
        existing_first = week_urls[0][1]
        seen_weeks.add(existing_first)
        for n in detected_nums:
            if n <= 1:
                continue
            candidate_url = f"{base_learn}/home/module/{n}"
            if candidate_url not in seen_weeks:
                seen_weeks.add(candidate_url)
                week_urls.append((f"Module {n}", candidate_url))

    modules: list[DiscoveredModule] = []
    for mod_name, w_url in week_urls:
        if page.url.split("?")[0].rstrip("/") != w_url:
            navigated_via_spa = False
            target_path = urlsplit(w_url).path
            if hasattr(page, "wait_for_function") and target_path:
                try:
                    mod_link = page.locator(module_link_selector(target_path)).first
                    if mod_link.count() > 0:
                        prev_sig = {"href": "", "h1": ""}
                        if hasattr(page, "evaluate"):
                            try:
                                raw_sig = page.evaluate(
                                    """(sel) => {
                                        const root = document.querySelector('main, [role="main"]') || document;
                                        const firstLink = root.querySelector(sel);
                                        const h1 = root.querySelector('h1') || document.querySelector('h1');
                                        return {
                                            href: firstLink ? (firstLink.getAttribute('href') || '') : '',
                                            h1: h1 ? (h1.innerText || '').trim() : '',
                                        };
                                    }""",
                                    MODULE_CONTENT_WAIT_SELECTOR,
                                )
                                if isinstance(raw_sig, dict):
                                    prev_sig = {
                                        "href": str(raw_sig.get("href") or ""),
                                        "h1": str(raw_sig.get("h1") or ""),
                                    }
                            except Exception:
                                pass
                        mod_link.click(timeout=3000)
                        page.wait_for_function(
                            """(args) => {
                                if (!location.pathname.includes(args.path)) return false;
                                const root = document.querySelector('main, [role="main"]') || document;
                                const firstLink = root.querySelector(args.itemSel);
                                const curHref = firstLink ? (firstLink.getAttribute('href') || '') : '';
                                const h1 = root.querySelector('h1') || document.querySelector('h1');
                                const curH1 = h1 ? (h1.innerText || '').trim() : '';
                                if (args.prevHref) {
                                    return Boolean(curHref && curHref !== args.prevHref);
                                }
                                if (args.prevH1) {
                                    return Boolean(curH1 && curH1 !== args.prevH1);
                                }
                                return Boolean(curHref || curH1);
                            }""",
                            arg={
                                "path": target_path,
                                "itemSel": MODULE_CONTENT_WAIT_SELECTOR,
                                "prevHref": prev_sig["href"],
                                "prevH1": prev_sig["h1"],
                            },
                            timeout=8000,
                        )
                        navigated_via_spa = True
                except Exception:
                    navigated_via_spa = False
            if not navigated_via_spa:
                page.goto(w_url, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.locator(item_wait_selector).first.wait_for(state="attached", timeout=20000)
                except Exception:
                    page.wait_for_timeout(2000)
            _wait_for_module_icons(page)
        else:
            _wait_for_module_icons(page)

        fast_items, dom_completed = _collect_dom_items_or_map(page, ITEM_LINK_SELECTOR)
        lessons: list[DiscoveredLesson] = []
        seen: set[str] = set()

        if fast_items is not None:
            for entry in fast_items:
                lesson = _build_lesson_from_fields(
                    href=str(entry.get("href") or ""),
                    raw_text=str(entry.get("text") or ""),
                    aria_label=str(entry.get("aria") or ""),
                    pre_completed=bool(entry.get("completed")),
                    course_path=course_path,
                    seen=seen,
                )
                if lesson is not None:
                    lessons.append(lesson)
        else:
            lesson_links = page.locator(ITEM_LINK_SELECTOR).all()
            for link in lesson_links:
                try:
                    href = link.get_attribute("href") or ""
                    canonical = _coursera_url(href) if href else None
                    raw_text = (link.inner_text() or "").strip()
                    try:
                        aria_label = (link.get_attribute("aria-label") or "").strip()
                    except Exception:
                        aria_label = ""
                    lesson = _build_lesson_from_fields(
                        href=href,
                        raw_text=raw_text,
                        aria_label=aria_label,
                        pre_completed=bool(dom_completed.get(canonical or "", False)),
                        course_path=course_path,
                        seen=seen,
                    )
                    if lesson is not None:
                        lessons.append(lesson)
                except Exception:
                    continue

        if lessons:
            modules.append(DiscoveredModule(name=mod_name, lessons=lessons))

    # Fallback: if Coursera's sidebar hid Modules 2..N behind collapsed accordions or custom DOM,
    # probe /home/module/N directly when only 1 module was found or detected_nums indicates more modules.
    expected_max = max(detected_nums) if detected_nums else 0
    should_probe = (
        hasattr(page, "evaluate")
        and bool(modules)
        and (
            (len(modules) == 1 and len(week_urls) == 1)
            or len(detected_nums) > len(modules)
            or expected_max > len(modules)
        )
    )
    if should_probe:
        global_seen_urls = {lsn.url for mod in modules for lsn in mod.lessons}
        seen_week_paths = {urlsplit(u).path.rstrip("/").lower() for _, u in week_urls}
        max_probe = max(16, expected_max)
        for mod_num in range(2, max_probe + 1):
            mod_suffix = f"/home/module/{mod_num}"
            week_suffix = f"/home/week/{mod_num}"
            if any(p.endswith(mod_suffix) or p.endswith(week_suffix) for p in seen_week_paths):
                continue
            probe_url = f"{base_learn}/home/module/{mod_num}"
            try:
                page.goto(probe_url, wait_until="domcontentloaded", timeout=30000)
                cur_probe = (getattr(page, "url", "") or "").split("?")[0].rstrip("/").lower()
                if not (
                    cur_probe.endswith(mod_suffix)
                    or cur_probe.endswith(week_suffix)
                ):
                    week_probe_url = f"{base_learn}/home/week/{mod_num}"
                    page.goto(week_probe_url, wait_until="domcontentloaded", timeout=30000)
                    cur_probe = (getattr(page, "url", "") or "").split("?")[0].rstrip("/").lower()
                    if not (
                        cur_probe.endswith(mod_suffix)
                        or cur_probe.endswith(week_suffix)
                    ):
                        break
                try:
                    page.locator(item_wait_selector).first.wait_for(state="attached", timeout=12000)
                except Exception:
                    break
                _wait_for_module_icons(page)
                fast_items, _ = _collect_dom_items_or_map(page, ITEM_LINK_SELECTOR)
                if not fast_items:
                    break
                mod_lessons: list[DiscoveredLesson] = []
                seen_mod: set[str] = set()
                for entry in fast_items:
                    lesson = _build_lesson_from_fields(
                        href=str(entry.get("href") or ""),
                        raw_text=str(entry.get("text") or ""),
                        aria_label=str(entry.get("aria") or ""),
                        pre_completed=bool(entry.get("completed")),
                        course_path=course_path,
                        seen=seen_mod,
                    )
                    if lesson is not None:
                        mod_lessons.append(lesson)
                new_urls = {lsn.url for lsn in mod_lessons} - global_seen_urls
                if not new_urls:
                    break
                global_seen_urls.update(new_urls)
                modules.append(DiscoveredModule(name=f"Module {mod_num}", lessons=mod_lessons))
            except Exception:
                break

    return modules
