"""Playwright lesson navigation, modal guarding, and ungraded item completion."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.browser.course_discovery import (
    DiscoveredCourse,
    DiscoveredLesson,
    _extract_course_slug,
)
from app.browser.lesson_classifier import (
    is_completable_non_video,
    is_graded_or_quiz,
    item_type_from_href,
)
from app.browser.pdf_exporter import export_lesson_to_pdf
from app.browser.selectors import (
    BLOCKING_MODAL_SELECTOR,
    COACH_CONFIRM_END_BUTTON_SELECTOR,
    COACH_DIALOGUE_RELOAD_WAIT_SELECTOR,
    COACH_DIALOGUE_WAIT_SELECTOR,
    COACH_END_DIALOGUE_BUTTON_SELECTOR,
    COACH_JOIN_BUTTON_SELECTOR,
    COACH_START_DIALOGUE_BUTTON_SELECTOR,
    COACH_TRY_AGAIN_BUTTON_SELECTOR,
    DISCUSSION_INPUT_SELECTOR,
    DISCUSSION_REPLY_BUTTON_SELECTOR,
    DISCUSSION_SUBMITTED_SELECTOR,
    DISCUSSION_WAIT_SELECTOR,
    MODAL_DISMISS_BUTTON_SELECTOR,
    READING_ALREADY_DONE_SELECTOR,
    READING_MAIN_MARK_COMPLETE_SELECTOR,
    READING_MARK_COMPLETE_SELECTOR,
    READING_WAIT_SELECTOR,
    UNGRADED_APP_AGREE_LABEL_SELECTOR,
    UNGRADED_APP_AGREE_LABEL_VISIBLE_SELECTOR,
    UNGRADED_APP_CHECKBOX_SELECTOR,
    UNGRADED_APP_LAUNCH_BUTTON_SELECTOR,
    UNGRADED_APP_MAIN_CHECKBOX_SELECTOR,
    UNGRADED_APP_RELOAD_WAIT_SELECTOR,
    UNGRADED_APP_WAIT_SELECTOR,
    VIDEO_PLAY_BUTTON_SELECTOR,
    VIDEO_SELECTOR,
    VIDEO_SKIP_CONTINUE_CONTAINER_SELECTOR,
    lesson_outline_link_selector,
)
from app.organizer import sanitize_filename

_MUTE_MEDIA_SCRIPT = """() => {
    const mute = (element) => {
        if (!(element instanceof HTMLMediaElement)) return;
        element.muted = true;
        element.volume = 0;
    };
    document.querySelectorAll("audio, video").forEach(mute);
    document.addEventListener("play", (event) => mute(event.target), true);
    const observer = new MutationObserver((records) => {
        for (const record of records) {
            for (const node of record.addedNodes) {
                if (node instanceof HTMLMediaElement) mute(node);
                else if (node instanceof Element) {
                    node.querySelectorAll("audio, video").forEach(mute);
                }
            }
        }
    });
    if (document.documentElement) {
        observer.observe(document.documentElement, { childList: true, subtree: true });
    }
}"""


class LessonCompletionMixin:
    """Mixin handling ungraded Coursera lesson navigation and completion."""

    @staticmethod
    def _iter_active_frames(page: Page) -> list[Any]:
        frames: list[Any] = [page]
        raw_frames = getattr(page, "frames", None)
        if not raw_frames:
            return frames
        main_frame = getattr(page, "main_frame", None)
        try:
            for frame in raw_frames:
                if frame is None or frame is page or frame is main_frame:
                    continue
                try:
                    if hasattr(frame, "is_detached") and frame.is_detached():
                        continue
                except Exception:
                    continue
                frames.append(frame)
        except TypeError:
            pass
        return frames

    @classmethod
    def _find_frame_with_selector(cls, page: Page, selector: str) -> Any:
        if hasattr(page, "locator"):
            try:
                if page.locator(selector).count() > 0:
                    return page
            except Exception:
                pass
        for frame in cls._iter_active_frames(page):
            if frame is page or not hasattr(frame, "locator"):
                continue
            try:
                if frame.locator(selector).count() > 0:
                    return frame
            except Exception:
                continue
        return page

    def _resolve_video_frame(self, page: Page) -> Any:
        raw_frames = getattr(page, "frames", None)
        if not raw_frames:
            return page
        for frame in self._iter_active_frames(page):
            try:
                if hasattr(frame, "evaluate") and frame.evaluate(
                    """() => {
                        for (const v of document.querySelectorAll('video')) {
                            if (v.offsetParent !== null && (v.videoWidth > 0 || v.readyState >= 1)) {
                                return true;
                            }
                        }
                        return false;
                    }"""
                ):
                    return frame
            except Exception:
                continue
        for frame in self._iter_active_frames(page):
            try:
                if hasattr(frame, "locator") and frame.locator(VIDEO_SELECTOR).count() > 0:
                    return frame
            except Exception:
                continue
        return page

    def _is_item_locked(self, page: Page, lesson_url: str = "") -> bool:
        if not hasattr(page, "evaluate") or not hasattr(page, "locator"):
            return False
        try:
            locked = bool(
                page.evaluate(
                    """() => {
                        const main = document.querySelector('main, [role="main"]') || document.body;
                        if (!main) return false;
                        // A genuinely locked item never shows an active video or Mark-as-completed button.
                        if (main.querySelector('video, [data-testid="mark-complete"]')) {
                            return false;
                        }
                        const txt = (main.innerText || '').toLowerCase();
                        return (
                            txt.includes('this item is locked') ||
                            txt.includes('locked until') ||
                            txt.includes('unlock this item') ||
                            txt.includes('unlocks on') ||
                            txt.includes('upgrade to unlock') ||
                            txt.includes('complete the previous')
                        );
                    }"""
                )
            )
        except Exception:
            locked = False
        if locked and lesson_url and hasattr(self, "_locked_item_urls"):
            self._locked_item_urls.add(lesson_url)
        return locked

    @staticmethod
    def _is_same_course_non_login_url(target_url: str, now_url: str) -> bool:
        if not now_url:
            return False
        low = now_url.lower()
        if "/login" in low or "authmode=login" in low:
            return False
        target_slug = _extract_course_slug(target_url)
        now_slug = _extract_course_slug(now_url)
        if target_slug and now_slug:
            return target_slug.lower() == now_slug.lower()
        return True

    @staticmethod
    def _lesson_outline_fragment(lesson_url: str) -> str:
        """Return a unique href fragment (e.g. '/lecture/LE3rD') to locate this item in Coursera's outline."""
        parts = [p for p in urlsplit(lesson_url or "").path.split("/") if p]
        if len(parts) >= 4 and parts[0].lower() == "learn":
            return f"/{parts[2]}/{parts[3]}"
        if (
            len(parts) >= 6
            and parts[0].lower() in {"programs", "organizations"}
            and parts[2].lower() == "learn"
        ):
            return f"/{parts[4]}/{parts[5]}"
        return urlsplit(lesson_url or "").path.rstrip("/")

    def _is_outline_item_completed(self, page: Page, lesson_url: str) -> bool:
        """Check whether Coursera's sidebar outline link for this lesson already shows Completed."""
        fragment = self._lesson_outline_fragment(lesson_url)
        if not fragment or not hasattr(page, "evaluate"):
            return False
        try:
            return bool(
                page.evaluate(
                    r"""(frag) => {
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
                        for (const a of document.querySelectorAll('a[href]')) {
                            const href = a.getAttribute('href') || '';
                            if (!href.includes(frag)) continue;
                            const aria = (a.getAttribute('aria-label') || '').toLowerCase();
                            if (/\bcompleted\b/.test(aria)) return true;
                            const container = a.closest('li') || a.parentElement || a;
                            for (const svg of container.querySelectorAll('svg')) {
                                const st = window.getComputedStyle(svg);
                                if (isGreenRgb(st.color) || isGreenRgb(st.fill)) return true;
                                for (const p of svg.querySelectorAll('path')) {
                                    const ps = window.getComputedStyle(p);
                                    const d = p.getAttribute('d') || '';
                                    if (isGreenRgb(ps.fill) || d.startsWith('M8.938 10.875l-1.25-1.23')) {
                                        return true;
                                    }
                                }
                            }
                            for (const el of container.querySelectorAll('[data-testid], [aria-label], [title], title')) {
                                const tid = el.getAttribute('data-testid') || '';
                                if (tid && !tid.includes('WeekSingleItemDisplay') && !notDoneRe.test(tid) && testidRe.test(tid)) {
                                    return true;
                                }
                                const elAria = el.getAttribute('aria-label') || '';
                                const elTitle = el.getAttribute('title') || '';
                                const tagTxt = (el.tagName && el.tagName.toLowerCase() === 'title') ? (el.textContent || '') : '';
                                if (
                                    (elAria && completedTextRe.test(elAria))
                                    || (elTitle && completedTextRe.test(elTitle))
                                    || (tagTxt && completedTextRe.test(tagTxt))
                                ) {
                                    return true;
                                }
                            }
                        }
                        return false;
                    }""",
                    fragment,
                )
            )
        except Exception:
            return False

    def _wait_for_video_ready(self, page: Page) -> Any:
        """Attach video element (supporting child iframes) and ensure duration is positive finite."""
        target = self._resolve_video_frame(page)
        video = target.locator(VIDEO_SELECTOR).first
        try:
            video.wait_for(state="attached", timeout=18000)
        except PlaywrightTimeoutError:
            try:
                page.reload(wait_until="domcontentloaded", timeout=45000)
                if hasattr(page, "bring_to_front"):
                    page.bring_to_front()
                self._mute_page_audio(page)
            except Exception:
                pass
            target = self._resolve_video_frame(page)
            video = target.locator(VIDEO_SELECTOR).first
            video.wait_for(state="attached", timeout=18000)

        if target is not page:
            self._mute_page_audio(target)

        try:
            target.wait_for_function(
                """() => {
                    const v = document.querySelector('video');
                    return !!(v && v.duration && isFinite(v.duration) && v.duration > 0);
                }""",
                timeout=8000,
            )
        except PlaywrightTimeoutError:
            try:
                play_btn = target.locator(VIDEO_PLAY_BUTTON_SELECTOR).first
                if play_btn.count() > 0:
                    play_btn.click(timeout=2000)
            except Exception:
                pass
            try:
                target.evaluate(
                    """() => {
                        const v = document.querySelector('video');
                        if (v) {
                            v.muted = true;
                            v.volume = 0;
                            v.play().catch(() => {});
                        }
                    }"""
                )
            except Exception:
                pass
            target.wait_for_function(
                """() => {
                    const v = document.querySelector('video');
                    return !!(v && v.duration && isFinite(v.duration) && v.duration > 0);
                }""",
                timeout=22000,
            )

        try:
            target.wait_for_function(
                """() => {
                    const v = document.querySelector('video');
                    if (!v || !v.duration || !isFinite(v.duration)) return false;
                    if (v.readyState < 2) return false;
                    if (v.seekable && v.seekable.length > 0) {
                        return v.seekable.end(v.seekable.length - 1) >= Math.max(0, v.duration - 4);
                    }
                    return true;
                }""",
                timeout=4000,
            )
        except PlaywrightTimeoutError:
            pass
        return target

    def _navigate_to_lesson(
        self, page: Page, lesson_url: str, goto_timeout: int = 45000
    ) -> None:
        """Prefer instant same-course React sidebar SPA navigation; fall back to page.goto."""
        current_raw = getattr(page, "url", "") or ""
        current_url = current_raw.split("?")[0].rstrip("/")
        target_url = lesson_url.split("?")[0].rstrip("/")
        if current_url == target_url:
            return

        current_slug = _extract_course_slug(current_raw)
        target_slug = _extract_course_slug(lesson_url)
        if (
            current_slug
            and target_slug
            and current_slug.lower() == target_slug.lower()
            and hasattr(page, "wait_for_function")
            and hasattr(page, "evaluate")
        ):
            fragment = self._lesson_outline_fragment(lesson_url)
            if fragment:
                try:
                    raw_prev = page.evaluate(
                        """() => {
                            const v = document.querySelector('video');
                            const src = v ? (v.currentSrc || v.src || '') : '';
                            if (v) v.setAttribute('data-coursera-stale', '1');
                            const h1 = (document.querySelector('h1')?.innerText || '').trim();
                            return { src, h1 };
                        }"""
                    )
                    prev = raw_prev if isinstance(raw_prev, dict) else {"src": "", "h1": ""}
                    nav_link = page.locator(lesson_outline_link_selector(fragment)).first
                    if nav_link.count() > 0:
                        nav_link.click(timeout=2000)
                        page.wait_for_function(
                            "(frag) => location.pathname.includes(frag)",
                            arg=fragment,
                            timeout=4500,
                        )
                        stale_timed_out = False
                        if prev.get("src") or prev.get("h1"):
                            try:
                                page.wait_for_function(
                                    """(p) => {
                                        const v = document.querySelector('video');
                                        if (v && v.getAttribute('data-coursera-stale') === '1') {
                                            const curSrc = v.currentSrc || v.src || '';
                                            if (curSrc === p.src) return false;
                                        }
                                        const h1 = (document.querySelector('h1')?.innerText || '').trim();
                                        if (p.h1 && h1 && h1 === p.h1) return false;
                                        return true;
                                    }""",
                                    arg=prev,
                                    timeout=3500,
                                )
                            except PlaywrightTimeoutError:
                                stale_timed_out = True
                            except Exception:
                                pass
                        if not stale_timed_out:
                            return
                except Exception:
                    pass

        page.goto(lesson_url, wait_until="domcontentloaded", timeout=goto_timeout)

    def _dismiss_blocking_modal(self, page: Page) -> bool:
        """Close non-payment Coursera overlay modals (e.g. tips/goals/welcome) that intercept clicks."""
        if not hasattr(page, "locator"):
            return False
        try:
            modal = page.locator(BLOCKING_MODAL_SELECTOR).first
            if modal.count() == 0:
                return False
            modal_text = ""
            try:
                modal_text = (modal.inner_text(timeout=1000) or "").lower()
            except Exception:
                modal_text = ""
            if any(
                term in modal_text
                for term in (
                    "credit card",
                    "payment",
                    "checkout",
                    "billing",
                    "submit your assignment",
                    "honors",
                    "honor code",
                )
            ):
                if hasattr(page, "keyboard"):
                    page.keyboard.press("Escape")
                return False

            dismiss_btn = modal.locator(MODAL_DISMISS_BUTTON_SELECTOR).first
            if dismiss_btn.count() > 0:
                dismiss_btn.click(timeout=2000)
                page.wait_for_timeout(250)
                return modal.count() == 0
            if hasattr(page, "keyboard"):
                page.keyboard.press("Escape")
                page.wait_for_timeout(250)
                return modal.count() == 0
        except Exception:
            return False
        return False

    def _mute_page_audio(self, page: Page) -> None:
        try:
            page.evaluate(_MUTE_MEDIA_SCRIPT)
        except Exception as exc:
            self._emit(
                "Could not mute media in the Coursera tab "
                f"({type(exc).__name__}); check the browser's mute setting."
            )

    def _complete_video_lesson(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Start the video, seek cleanly to the real end (recovering mid-video clamps), and confirm completion."""
        try:
            target_url = lesson_url.split("?")[0].rstrip("/")
            self._navigate_to_lesson(page, lesson_url)
            if self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Already green-checked, skipping video: {title}")
                return True
            if self._is_item_locked(page, lesson_url):
                self._emit(f"Skipped locked item (requires prior manual submission): {title}")
                return False
            self._mute_page_audio(page)
            resolved_frame = self._wait_for_video_ready(page)
            if not getattr(page, "frames", None):
                video_frame = page
            elif (
                resolved_frame is not None
                and hasattr(resolved_frame, "evaluate")
                and resolved_frame in self._iter_active_frames(page)
            ):
                video_frame = resolved_frame
            else:
                video_frame = page

            if self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Already green-checked, skipping video: {title}")
                return True

            video_frame.evaluate(
                """() => {
                    try {
                        window.localStorage.setItem('videoResolution', '240p');
                        window.localStorage.setItem('videoPlayerResolution', '240p');
                    } catch (_) {}
                    try {
                        if (window.videojs && window.videojs.players) {
                            for (const p of Object.values(window.videojs.players)) {
                                if (p && typeof p.qualityLevels === 'function') {
                                    const ql = p.qualityLevels();
                                    let minIdx = -1, minH = 99999;
                                    for (let i = 0; i < ql.length; i++) {
                                        const h = ql[i].height || ql[i].bitrate || 99999;
                                        if (h < minH) { minH = h; minIdx = i; }
                                    }
                                    if (minIdx >= 0) {
                                        for (let i = 0; i < ql.length; i++) ql[i].enabled = (i === minIdx);
                                    }
                                }
                            }
                        }
                    } catch (_) {}
                    const v = document.querySelector('video');
                    if (v) {
                        v.muted = true;
                        v.volume = 0;
                        v.playbackRate = 2.0;
                        const bigPlay = document.querySelector('.vjs-big-play-button');
                        if (v.paused && bigPlay && bigPlay.offsetParent !== null) {
                            bigPlay.click();
                        }
                        v.play().catch(() => {});
                        if (v.duration && isFinite(v.duration) && v.duration > 1.5) {
                            if (v.duration > 6.0) {
                                v.currentTime = 1.0;
                                v.dispatchEvent(new Event('timeupdate'));
                                v.currentTime = Math.floor(v.duration * 0.5);
                                v.dispatchEvent(new Event('timeupdate'));
                            }
                            v.currentTime = Math.max(0, v.duration - 1.5);
                            v.dispatchEvent(new Event('timeupdate'));
                        }
                    }
                }"""
            )

            fragment = self._lesson_outline_fragment(lesson_url)
            skip_containers = VIDEO_SKIP_CONTINUE_CONTAINER_SELECTOR
            deadline = time.monotonic() + 24.0
            ended_at: float | None = None
            saw_near_end = False
            reseek_count = 0
            replayed_on_end = False
            completed = False

            while time.monotonic() < deadline and not self._stop_event.is_set():
                if self._pause_event.is_set():
                    pause_started = time.monotonic()
                    while self._pause_event.is_set() and not self._stop_event.is_set():
                        time.sleep(0.25)
                    deadline += time.monotonic() - pause_started

                try:
                    state = video_frame.evaluate(
                        """(args) => {
                            const { frag, allowReseek } = args;
                            const isInModal = (el) => Boolean(el.closest('[role="dialog"], [role="alertdialog"], .cds-Modal-container'));
                            const containers = args.skipContainers
                                ? Array.from(document.querySelectorAll(args.skipContainers))
                                : [];
                            const scopedButtons = containers.length
                                ? containers.flatMap(c => Array.from(c.querySelectorAll('button')))
                                : Array.from(document.querySelectorAll('button'));
                            for (const b of scopedButtons) {
                                if (isInModal(b)) continue;
                                const txt = (b.innerText || '').trim();
                                if ((txt === 'Skip' || txt === 'Continue') && b.offsetParent !== null) {
                                    b.click();
                                    break;
                                }
                            }
                            const outline = frag
                                ? Array.from(document.querySelectorAll('a[href]')).find(
                                    a => (a.getAttribute('href') || '').includes(frag)
                                )
                                : null;
                            const outlineAria = outline ? (outline.getAttribute('aria-label') || '').toLowerCase() : '';
                            let outlineCompleted = /\\bcompleted\\b/.test(outlineAria);
                            if (!outlineCompleted && outline) {
                                const row = outline.closest('li') || outline.parentElement || outline;
                                const isGreen = (val) => {
                                    const m = /rgba?\\(\\s*(\\d+)\\s*,\\s*(\\d+)\\s*,\\s*(\\d+)/i.exec(val || '');
                                    if (!m) return false;
                                    const r = Number(m[1]), g = Number(m[2]), b = Number(m[3]);
                                    return g >= 90 && g > r + 35 && g > b + 35;
                                };
                                for (const svg of row.querySelectorAll('svg')) {
                                    const st = window.getComputedStyle(svg);
                                    if (isGreen(st.color) || isGreen(st.fill)) { outlineCompleted = true; break; }
                                    for (const p of svg.querySelectorAll('path')) {
                                        const pst = window.getComputedStyle(p);
                                        const d = p.getAttribute('d') || '';
                                        if (isGreen(pst.fill) || d.startsWith('M8.938 10.875l-1.25-1.23')) {
                                            outlineCompleted = true; break;
                                        }
                                    }
                                    if (outlineCompleted) break;
                                }
                            }
                            const v = document.querySelector('video');
                            if (!v) {
                                return { missingVideo: true, outlineCompleted };
                            }
                            const dur = (v.duration && isFinite(v.duration)) ? v.duration : 0;
                            const cur = (v.currentTime && isFinite(v.currentTime)) ? v.currentTime : 0;
                            const ended = Boolean(v.ended);
                            const nearEnd = dur > 0 && cur >= Math.max(0, dur - 3.5);
                            let reseeked = false;
                            if (!ended && !outlineCompleted) {
                                if (v.paused) {
                                    v.muted = true;
                                    v.volume = 0;
                                    v.playbackRate = 2.0;
                                    const bigPlay = document.querySelector('.vjs-big-play-button');
                                    if (bigPlay && bigPlay.offsetParent !== null) {
                                        bigPlay.click();
                                    }
                                    v.play().catch(() => {});
                                }
                                if (allowReseek && dur > 4.0 && cur < dur - 3.5) {
                                    v.currentTime = Math.max(0, dur - 1.5);
                                    reseeked = true;
                                }
                            }
                            return { missingVideo: false, ended, nearEnd, outlineCompleted, reseeked };
                        }""",
                        {"frag": fragment, "allowReseek": reseek_count < 6, "skipContainers": skip_containers},
                    )
                except Exception:
                    # Coursera auto-advance may navigate mid-evaluate right after video ends
                    now_url = getattr(page, "url", "").split("?")[0].rstrip("/")
                    if saw_near_end and now_url and now_url != target_url and self._is_same_course_non_login_url(lesson_url, now_url):
                        completed = True
                        break
                    page.wait_for_timeout(150)
                    continue

                if isinstance(state, dict):
                    if state.get("reseeked"):
                        reseek_count += 1
                    if state.get("nearEnd") or state.get("ended"):
                        saw_near_end = True
                    outline_done = bool(state.get("outlineCompleted"))
                    if not outline_done:
                        outline_done = self._is_outline_item_completed(page, lesson_url)
                    if outline_done:
                        completed = True
                        break
                    if state.get("ended"):
                        if ended_at is None:
                            ended_at = time.monotonic()
                        elif time.monotonic() - ended_at >= 1.2:
                            if not replayed_on_end and hasattr(page, "locator"):
                                replayed_on_end = True
                                ended_at = None
                                try:
                                    video_frame.evaluate(
                                        """() => {
                                            const v = document.querySelector('video');
                                            if (v && v.duration && isFinite(v.duration)) {
                                                if (v.duration > 6.0) {
                                                    v.currentTime = 1.0;
                                                    v.dispatchEvent(new Event('timeupdate'));
                                                    v.currentTime = Math.floor(v.duration * 0.5);
                                                    v.dispatchEvent(new Event('timeupdate'));
                                                }
                                                v.currentTime = Math.max(0, v.duration - 2.0);
                                                v.dispatchEvent(new Event('timeupdate'));
                                                v.play().catch(() => {});
                                            }
                                        }"""
                                    )
                                except Exception:
                                    pass
                            elif not hasattr(page, "locator") or time.monotonic() - ended_at >= 3.2:
                                # On real browsers, verify sidebar turned green (if outline link exists in DOM);
                                # if outline link exists and is STILL not green, return False so course recheck retries it!
                                has_outline_link = False
                                if hasattr(page, "evaluate") and fragment:
                                    try:
                                        has_outline_link = bool(
                                            page.evaluate(
                                                "(f) => Array.from(document.querySelectorAll('a[href]')).some(a => (a.getAttribute('href') || '').includes(f))",
                                                fragment,
                                            )
                                        )
                                    except Exception:
                                        has_outline_link = False
                                if has_outline_link and not self._is_outline_item_completed(page, lesson_url):
                                    completed = False
                                else:
                                    completed = True
                                break
                    now_url = getattr(page, "url", "").split("?")[0].rstrip("/")
                    if saw_near_end and (
                        (state.get("missingVideo") and ended_at is not None)
                        or (now_url and now_url != target_url and self._is_same_course_non_login_url(lesson_url, now_url))
                    ):
                        completed = True
                        break
                elif state:
                    completed = True
                    break

                page.wait_for_timeout(100)

            if not completed:
                self._emit(f"Video did not reach end during auto-complete: {title}")
                return False
            self._emit(f"Marked video complete: {title}")
            return True
        except Exception as exc:
            self._emit(f"Could not auto-complete video '{title}': {exc}")
            return False

    def _complete_ungraded_app_item(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Accept responsible-use checkbox, launch ungraded app item, close popup tab, and verify completion."""
        if self._is_item_locked(page, lesson_url):
            self._emit(f"Skipped locked item (requires prior manual submission): {title}")
            return False

        target_frame = self._find_frame_with_selector(page, UNGRADED_APP_WAIT_SELECTOR)
        try:
            target_frame.locator(UNGRADED_APP_WAIT_SELECTOR).first.wait_for(
                state="attached", timeout=25000
            )
        except PlaywrightTimeoutError:
            target_frame = self._find_frame_with_selector(page, UNGRADED_APP_WAIT_SELECTOR)
            if target_frame is page:
                try:
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    target_frame = self._find_frame_with_selector(page, UNGRADED_APP_RELOAD_WAIT_SELECTOR)
                    target_frame.locator(UNGRADED_APP_RELOAD_WAIT_SELECTOR).first.wait_for(
                        state="attached", timeout=15000
                    )
                except PlaywrightTimeoutError:
                    pass

        if self._is_outline_item_completed(page, lesson_url):
            self._emit(f"Already completed ungraded app: {title}")
            return True

        cb = target_frame.locator(UNGRADED_APP_MAIN_CHECKBOX_SELECTOR).first
        if cb.count() == 0:
            cb = target_frame.locator(UNGRADED_APP_CHECKBOX_SELECTOR).first
        if cb.count() > 0:
            try:
                if not cb.is_checked():
                    try:
                        cb.check(timeout=5000)
                    except Exception:
                        target_frame.locator(UNGRADED_APP_AGREE_LABEL_SELECTOR).first.click(timeout=5000)
            except Exception:
                pass
        else:
            agree_lbl = target_frame.locator(UNGRADED_APP_AGREE_LABEL_VISIBLE_SELECTOR).first
            if agree_lbl.count() > 0:
                agree_lbl.click(timeout=5000)

        launch_btn = target_frame.locator(UNGRADED_APP_LAUNCH_BUTTON_SELECTOR).first
        try:
            launch_btn.wait_for(state="visible", timeout=8000)
        except PlaywrightTimeoutError:
            self._emit(f"Ungraded app did not show Launch App button: {title}")
            return False

        wait_enable_until = time.monotonic() + 5.0
        while time.monotonic() < wait_enable_until:
            try:
                if not launch_btn.is_disabled():
                    break
            except Exception:
                break
            page.wait_for_timeout(300)

        try:
            if launch_btn.is_disabled():
                self._emit(f"Launch App remained disabled after checking agreement: {title}")
                return False
        except Exception:
            pass

        context = getattr(page, "context", None)
        old_pages = set(context.pages) if context is not None else set()
        opened_page: Page | None = None
        try:
            if context is not None and hasattr(context, "expect_page"):
                with context.expect_page(timeout=8000) as popup_info:
                    launch_btn.click(timeout=5000)
                opened_page = popup_info.value
            else:
                launch_btn.click(timeout=5000)
        except PlaywrightTimeoutError:
            pass

        page.wait_for_timeout(1500)
        if context is not None:
            for extra in list(getattr(context, "pages", [])):
                if extra not in old_pages and extra != page:
                    opened_page = extra
                    try:
                        if not extra.is_closed():
                            extra.close()
                    except Exception:
                        pass
        if opened_page is not None:
            try:
                if not opened_page.is_closed():
                    opened_page.close()
            except Exception:
                pass
        try:
            if hasattr(page, "bring_to_front"):
                page.bring_to_front()
        except Exception:
            pass

        confirmed = False
        for _ in range(8):
            if self._is_outline_item_completed(page, lesson_url):
                confirmed = True
                break
            page.wait_for_timeout(500)
        if not confirmed and hasattr(page, "evaluate") and hasattr(page, "locator"):
            frag = self._lesson_outline_fragment(lesson_url)
            try:
                has_outline = bool(
                    frag and page.locator(lesson_outline_link_selector(frag)).count() > 0
                )
            except Exception:
                has_outline = False
            if has_outline:
                self._emit(f"Ungraded app launched, but completion not yet confirmed: {title}")
                return False

        self._emit(f"Marked ungraded app complete: {title}")
        return True

    def _complete_coach_dialogue(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Start a Coursera Coach Dialogue and end it via top-right End Dialogue -> Yes, end the Dialogue."""
        if self._is_item_locked(page, lesson_url):
            self._emit(f"Skipped locked item (requires prior manual submission): {title}")
            return False

        target_frame = self._find_frame_with_selector(page, COACH_DIALOGUE_WAIT_SELECTOR)
        try:
            target_frame.locator(COACH_DIALOGUE_WAIT_SELECTOR).first.wait_for(
                state="visible", timeout=25000
            )
        except PlaywrightTimeoutError:
            target_frame = self._find_frame_with_selector(page, COACH_DIALOGUE_WAIT_SELECTOR)
            if target_frame is page:
                try:
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    target_frame = self._find_frame_with_selector(page, COACH_DIALOGUE_RELOAD_WAIT_SELECTOR)
                    target_frame.locator(COACH_DIALOGUE_RELOAD_WAIT_SELECTOR).first.wait_for(
                        state="visible", timeout=15000
                    )
                except PlaywrightTimeoutError:
                    pass

        if self._is_outline_item_completed(page, lesson_url) or (
            target_frame.locator(COACH_TRY_AGAIN_BUTTON_SELECTOR).count() > 0
        ):
            self._emit(f"Already completed dialogue: {title}")
            return True

        start_btn = target_frame.locator(COACH_START_DIALOGUE_BUTTON_SELECTOR).first
        if start_btn.count() > 0:
            start_btn.click(timeout=5000)
            try:
                target_frame.locator(
                    f"{COACH_JOIN_BUTTON_SELECTOR}, {COACH_END_DIALOGUE_BUTTON_SELECTOR}"
                ).first.wait_for(state="visible", timeout=15000)
            except PlaywrightTimeoutError:
                pass

        join_frame = self._find_frame_with_selector(page, COACH_JOIN_BUTTON_SELECTOR)
        join_btn = join_frame.locator(COACH_JOIN_BUTTON_SELECTOR).first
        if join_btn.count() > 0:
            join_btn.click(timeout=5000)
            try:
                join_frame.locator(COACH_END_DIALOGUE_BUTTON_SELECTOR).first.wait_for(
                    state="visible", timeout=15000
                )
            except PlaywrightTimeoutError:
                pass

        end_frame = self._find_frame_with_selector(page, COACH_END_DIALOGUE_BUTTON_SELECTOR)
        end_btn = end_frame.locator(COACH_END_DIALOGUE_BUTTON_SELECTOR).first
        if end_btn.count() > 0:
            end_btn.click(timeout=5000)
            try:
                self._find_frame_with_selector(page, COACH_CONFIRM_END_BUTTON_SELECTOR).locator(
                    COACH_CONFIRM_END_BUTTON_SELECTOR
                ).first.wait_for(state="visible", timeout=10000)
            except PlaywrightTimeoutError:
                pass

        confirm_frame = self._find_frame_with_selector(page, COACH_CONFIRM_END_BUTTON_SELECTOR)
        confirm_btn = confirm_frame.locator(COACH_CONFIRM_END_BUTTON_SELECTOR).first
        if confirm_btn.count() > 0:
            confirm_btn.click(timeout=5000)
            confirmed = False
            for _ in range(12):
                try_again_frame = self._find_frame_with_selector(page, COACH_TRY_AGAIN_BUTTON_SELECTOR)
                if self._is_outline_item_completed(page, lesson_url) or (
                    try_again_frame.locator(COACH_TRY_AGAIN_BUTTON_SELECTOR).count() > 0
                ):
                    confirmed = True
                    break
                page.wait_for_timeout(500)
            if not confirmed and hasattr(page, "locator"):
                self._emit(f"Coach dialogue end clicked, but completion not yet confirmed: {title}")
                return False
            self._emit(f"Marked reading/dialogue complete: {title}")
            return True

        return False

    def _complete_discussion_prompt(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Submit 'good' on optional/ungraded Coursera discussion prompts (never graded discussions)."""
        if self._is_item_locked(page, lesson_url):
            self._emit(f"Skipped locked item (requires prior manual submission): {title}")
            return False

        try:
            page.locator(DISCUSSION_WAIT_SELECTOR).first.wait_for(
                state="attached", timeout=12000
            )
        except PlaywrightTimeoutError:
            pass

        if (
            page.locator(DISCUSSION_SUBMITTED_SELECTOR).count() > 0
            or self._is_outline_item_completed(page, lesson_url)
        ):
            self._emit(f"Already completed discussion prompt: {title}")
            return True

        # Safety guard: only auto-reply when optional/ungraded, never on graded discussions.
        if hasattr(page, "evaluate"):
            try:
                is_optional = page.evaluate(
                    r"""() => {
                        const root = document.querySelector('main, [role="main"]') || document.body;
                        const txt = (root ? root.innerText : '').toLowerCase();
                        if (txt.includes('participation is optional')) return true;
                        const hasGraded = /graded\s+assignment|counts\s+toward\s+your\s+grade|to\s+pass\s*:/i.test(txt);
                        return !hasGraded;
                    }"""
                )
                if is_optional is False:
                    self._emit(f"Skipped graded discussion prompt (manual): {title}")
                    return False
            except Exception:
                pass

        input_loc = page.locator(DISCUSSION_INPUT_SELECTOR).first
        if input_loc.count() == 0:
            return False

        try:
            if hasattr(input_loc, "scroll_into_view_if_needed"):
                input_loc.scroll_into_view_if_needed(timeout=3000)
            input_loc.click(timeout=4000)
        except Exception:
            pass

        typed = False
        for action in (
            lambda: input_loc.fill("good", timeout=4000),
            lambda: input_loc.type("good", delay=15),
        ):
            try:
                action()
                typed = True
                break
            except Exception:
                continue
        if not typed and hasattr(page, "keyboard"):
            try:
                page.keyboard.type("good")
                typed = True
            except Exception:
                pass
        if not typed:
            return False

        if hasattr(page, "evaluate"):
            try:
                page.evaluate("() => window.scrollBy(0, 320)")
            except Exception:
                pass
        page.wait_for_timeout(200)

        reply_btn = page.locator(DISCUSSION_REPLY_BUTTON_SELECTOR).first
        if reply_btn.count() == 0:
            return False
        try:
            if hasattr(reply_btn, "scroll_into_view_if_needed"):
                reply_btn.scroll_into_view_if_needed(timeout=3000)
            reply_btn.click(timeout=5000)
        except Exception:
            return False

        submitted = False
        for _ in range(16):
            if (
                page.locator(DISCUSSION_SUBMITTED_SELECTOR).count() > 0
                or self._is_outline_item_completed(page, lesson_url)
            ):
                submitted = True
                break
            page.wait_for_timeout(500)
        if not submitted:
            return False

        if not self._is_outline_item_completed(page, lesson_url) and hasattr(page, "reload"):
            try:
                page.reload(wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(500)
            except Exception:
                pass

        self._emit(f"Marked reading/dialogue complete: {title}")
        return True

    def _complete_ungraded_widget_iframe(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Wait for an embedded ungradedWidget iframe (e.g. Articulate Rise) and scroll it to completion."""
        if not hasattr(page, "frames"):
            return False
        deadline = time.monotonic() + 14.0
        target_frame: Any = None
        while time.monotonic() < deadline and not self._stop_event.is_set():
            if self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Already completed ungraded widget: {title}")
                return True
            for frame in list(getattr(page, "frames", []) or []):
                if frame is page or frame is getattr(page, "main_frame", None):
                    continue
                try:
                    ready = frame.evaluate(
                        """() => {
                            const txt = (document.body?.innerText || '').trim().toLowerCase();
                            return txt.length > 20 && !txt.includes('your content is loading');
                        }"""
                    )
                    if ready:
                        target_frame = frame
                        break
                except Exception:
                    continue
            if target_frame is not None:
                break
            page.wait_for_timeout(500)

        if target_frame is None:
            return False

        for step in (0.35, 0.7, 1.0):
            if self._stop_event.is_set():
                return False
            try:
                target_frame.evaluate(
                    """(frac) => {
                        const scrollEl = (el) => {
                            if (el && el.scrollHeight > el.clientHeight + 20) {
                                el.scrollTop = Math.floor(el.scrollHeight * frac);
                            }
                        };
                        window.scrollTo(0, Math.floor(document.body.scrollHeight * frac));
                        scrollEl(document.documentElement);
                        scrollEl(document.body);
                        for (const el of document.querySelectorAll('div, main, section, article')) {
                            scrollEl(el);
                        }
                    }""",
                    step,
                )
            except Exception:
                break
            page.wait_for_timeout(200)
            if self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Marked ungraded widget complete: {title}")
                return True

        for _ in range(5):
            if self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Marked ungraded widget complete: {title}")
                return True
            page.wait_for_timeout(250)
        return False

    def _complete_reading_or_dialogue(
        self, page: Page, lesson_url: str, title: str
    ) -> bool:
        """Complete a reading, ungraded dialogue, ungraded plugin, or ungraded LTI app item."""
        try:
            self._navigate_to_lesson(page, lesson_url)

            item_type = item_type_from_href(lesson_url)
            if item_type == "ungradedlti":
                try:
                    if hasattr(page, "bring_to_front"):
                        page.bring_to_front()
                except Exception:
                    pass
                return self._complete_ungraded_app_item(page, lesson_url, title)
            if item_type == "discussionprompt":
                return self._complete_discussion_prompt(page, lesson_url, title)
            if item_type in ("coach", "dialogue", "roleplay", "role-play") or (
                item_type == ""
                and ("role play" in title.lower() or "roleplay" in title.lower())
            ):
                if self._complete_coach_dialogue(page, lesson_url, title):
                    return True

            if self._is_item_locked(page, lesson_url):
                self._emit(f"Skipped locked item (requires prior manual submission): {title}")
                return False

            wait_ms = 12000 if item_type in ("ungradedwidget", "ungraded-widget") else 6000
            try:
                page.locator(READING_WAIT_SELECTOR).first.wait_for(
                    state="attached", timeout=wait_ms
                )
            except PlaywrightTimeoutError:
                pass
            already_done = page.locator(READING_ALREADY_DONE_SELECTOR)
            if already_done.count() > 0 or self._is_outline_item_completed(page, lesson_url):
                self._emit(f"Already completed reading/dialogue: {title}")
                return True

            if self._is_item_locked(page, lesson_url):
                self._emit(f"Skipped locked item (requires prior manual submission): {title}")
                return False

            # Scroll outer Coursera main content pane below tall ungradedWidget <iframe> boxes
            # so "Mark as completed" / "Mark as done" below the fold becomes visible & clickable.
            if item_type in ("ungradedwidget", "ungraded-widget") and hasattr(page, "evaluate"):
                try:
                    page.evaluate(
                        """() => {
                            window.scrollTo(0, document.body.scrollHeight);
                            for (const el of document.querySelectorAll('#main, main, [role="main"], .rc-ItemView, div')) {
                                if (el.scrollHeight > el.clientHeight + 80) {
                                    el.scrollTop = el.scrollHeight;
                                }
                            }
                        }"""
                    )
                    page.wait_for_timeout(200)
                except Exception:
                    pass

            btn = page.locator(READING_MAIN_MARK_COMPLETE_SELECTOR).first
            if btn.count() == 0:
                btn = page.locator(READING_MARK_COMPLETE_SELECTOR).first
            if btn.count() > 0 and btn.is_visible():
                self._dismiss_blocking_modal(page)
                btn.scroll_into_view_if_needed()
                try:
                    btn.click(timeout=5000)
                except Exception:
                    self._dismiss_blocking_modal(page)
                    try:
                        btn.click(force=True, timeout=3000)
                    except Exception:
                        btn.evaluate("el => el.click()")
                confirmed = False
                for _ in range(30):
                    if self._is_outline_item_completed(page, lesson_url) or already_done.count() > 0:
                        confirmed = True
                        break
                    page.wait_for_timeout(100)
                if not confirmed:
                    frag = self._lesson_outline_fragment(lesson_url)
                    try:
                        has_outline = bool(
                            frag and page.locator(lesson_outline_link_selector(frag)).count() > 0
                        )
                    except Exception:
                        has_outline = False
                    if has_outline and btn.count() > 0 and btn.is_visible():
                        self._emit(f"Reading click did not confirm completion yet: {title}")
                        return False
                self._emit(f"Marked reading/dialogue complete: {title}")
                return True

            if btn.count() == 0:
                page.evaluate(
                    """() => {
                        window.scrollTo(0, document.body.scrollHeight);
                        for (const el of document.querySelectorAll('main, [role="main"], div')) {
                            if (el.scrollHeight > el.clientHeight + 100) {
                                el.scrollTop = el.scrollHeight;
                            }
                        }
                    }"""
                )
                page.wait_for_timeout(250)
            if page.locator(VIDEO_SELECTOR).count() > 0:
                try:
                    page.evaluate(
                        """() => {
                            const v = document.querySelector('video');
                            if (v) {
                                v.muted = true;
                                v.volume = 0;
                                v.playbackRate = 2.0;
                                v.play().catch(() => {});
                                if (v.duration && isFinite(v.duration) && v.duration > 1.5) {
                                    v.currentTime = Math.max(0, v.duration - 1.5);
                                }
                            }
                        }"""
                    )
                    page.wait_for_timeout(600)
                except Exception:
                    pass
            btn = page.locator(READING_MAIN_MARK_COMPLETE_SELECTOR).first
            if btn.count() == 0:
                btn = page.locator(READING_MARK_COMPLETE_SELECTOR).first
            try:
                btn.wait_for(state="visible", timeout=3500)
            except PlaywrightTimeoutError:
                pass
            if btn.count() > 0 and btn.is_visible():
                self._dismiss_blocking_modal(page)
                btn.scroll_into_view_if_needed()
                try:
                    btn.click(timeout=5000)
                except Exception:
                    self._dismiss_blocking_modal(page)
                    try:
                        btn.click(force=True, timeout=3000)
                    except Exception:
                        btn.evaluate("el => el.click()")
                confirmed = False
                for _ in range(30):
                    if self._is_outline_item_completed(page, lesson_url) or already_done.count() > 0:
                        confirmed = True
                        break
                    page.wait_for_timeout(100)
                if not confirmed:
                    frag = self._lesson_outline_fragment(lesson_url)
                    try:
                        has_outline = bool(
                            frag and page.locator(lesson_outline_link_selector(frag)).count() > 0
                        )
                    except Exception:
                        has_outline = False
                    if has_outline and btn.count() > 0 and btn.is_visible():
                        self._emit(f"Reading click did not confirm completion yet: {title}")
                        return False
                self._emit(f"Marked reading/dialogue complete: {title}")
                return True
            if already_done.count() > 0:
                self._emit(f"Already completed reading/dialogue: {title}")
                return True

            # Also check child iframes in case "Mark as completed" / "Mark as done" lives inside a widget iframe
            for frm in list(getattr(page, "frames", []) or []):
                if frm is page or frm is getattr(page, "main_frame", None):
                    continue
                try:
                    fbtn = frm.locator(READING_MARK_COMPLETE_SELECTOR).first
                    if fbtn.count() > 0 and fbtn.is_visible():
                        fbtn.scroll_into_view_if_needed()
                        try:
                            fbtn.click(timeout=3000)
                        except Exception:
                            fbtn.evaluate("el => el.click()")
                        for _ in range(30):
                            if self._is_outline_item_completed(page, lesson_url) or already_done.count() > 0:
                                self._emit(f"Marked reading/dialogue complete (iframe button): {title}")
                                return True
                            page.wait_for_timeout(100)
                except Exception:
                    continue

            # Fallback for SCORM / Articulate Rise / Macquarie ungradedWidgets that auto-complete via iframe scroll
            if item_type in ("ungradedwidget", "ungraded-widget"):
                if self._complete_ungraded_widget_iframe(page, lesson_url, title):
                    return True
                if hasattr(self, "_locked_item_urls"):
                    self._locked_item_urls.add(lesson_url)
            self._emit(f"Visited reading/dialogue without complete button: {title}")
            return False
        except Exception as exc:
            self._emit(f"Could not complete '{title}': {exc}")
            return False

    def _ensure_video_completed_in_run(
        self,
        page: Page,
        course: DiscoveredCourse,
        module_name: str,
        lesson: DiscoveredLesson,
    ) -> bool:
        if lesson.url in self._completion_succeeded_urls:
            return True
        if lesson.is_completed:
            self._completion_succeeded_urls.add(lesson.url)
            self._clear_failed_item(lesson.url, reset_streak=False)
            if hasattr(self, "_mark_lesson_checkpointed"):
                self._mark_lesson_checkpointed(course, module_name, lesson)
            self._emit(f"Already green-checked, skipping video: {lesson.title}")
            return True
        if self._complete_video_lesson(page, lesson.url, lesson.title):
            self._completion_succeeded_urls.add(lesson.url)
            self._clear_failed_item(lesson.url)
            self._bump_course_progress("video", True)
            if hasattr(self, "_mark_lesson_checkpointed"):
                self._mark_lesson_checkpointed(course, module_name, lesson)
            return True
        self._record_failed_item(course, module_name, lesson)
        self._bump_course_progress("video", False)
        return False

    def _process_non_video_lesson_in_run(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        lesson: DiscoveredLesson,
    ) -> None:
        if (
            self._auto_complete_videos
            and not is_graded_or_quiz(lesson.content_type, lesson.title, lesson.url)
            and is_completable_non_video(lesson.content_type, lesson.title, lesson.url)
        ):
            if lesson.is_completed:
                self._completion_succeeded_urls.add(lesson.url)
                self._clear_failed_item(lesson.url, reset_streak=False)
                self._mark_lesson_checkpointed(course, mod_name, lesson)
                self._emit(f"Already green-checked, skipping reading/dialogue: {lesson.title}")
            elif self._complete_reading_or_dialogue(page, lesson.url, lesson.title):
                self.readings_completed_count += 1
                self._completion_succeeded_urls.add(lesson.url)
                self._clear_failed_item(lesson.url)
                self._bump_course_progress("reading", True)
                self._mark_lesson_checkpointed(course, mod_name, lesson)
            else:
                self._record_failed_item(course, mod_name, lesson)
                self._bump_course_progress("reading", False)
            if (
                self._download_videos
                and hasattr(page, "context")
                and item_type_from_href(lesson.url) in ("ungradedwidget", "ungraded-widget", "supplement")
            ):
                try:
                    spec_title = str(getattr(course, "specialization_title", "") or "").strip()
                    course_dir = sanitize_filename(course.title)
                    mod_dir = sanitize_filename(mod_name or "Module 1")
                    dest_dir = (
                        self.library_root / sanitize_filename(spec_title) / course_dir / mod_dir
                        if spec_title
                        else self.library_root / course_dir / mod_dir
                    )
                    pdf_path, attachments = export_lesson_to_pdf(
                        page, lesson.url, lesson.title, dest_dir
                    )
                    if pdf_path is not None:
                        att_txt = f" (+{len(attachments)} attachment)" if attachments else ""
                        self._emit(f"Saved PDF: {pdf_path.name}{att_txt}")
                except Exception:
                    pass
            return

        self.non_video_skipped_count += 1
        if not lesson.is_completed and is_graded_or_quiz(
            lesson.content_type, lesson.title, lesson.url
        ):
            self._pending_manual_items.append((mod_name, lesson.title))
            self._pending_manual_records.append(
                {
                    "course_title": course.title,
                    "course_url": course.url,
                    "module_name": mod_name,
                    "title": lesson.title,
                    "content_type": lesson.content_type,
                    "url": lesson.url,
                }
            )
        self._emit(f"Skipped non-video: {lesson.title}")

    def _complete_video_only_lesson_in_run(
        self,
        page: Page,
        course: DiscoveredCourse,
        mod_name: str,
        lesson: DiscoveredLesson,
    ) -> None:
        if not self._auto_complete_videos:
            self._emit(f"Download Videos unchecked, skipping: {lesson.title}")
            return
        self.video_lesson_count += 1
        self.current_lesson = lesson.title
        if lesson.is_completed:
            self.completed_count += 1
            self._completion_succeeded_urls.add(lesson.url)
            self._clear_failed_item(lesson.url, reset_streak=False)
            self._mark_lesson_checkpointed(course, mod_name, lesson)
            self._emit(f"Already green-checked, skipping video: {lesson.title}")
        elif self._complete_video_lesson(page, lesson.url, lesson.title):
            self.completed_count += 1
            self._completion_succeeded_urls.add(lesson.url)
            self._clear_failed_item(lesson.url)
            self._bump_course_progress("video", True)
            self._mark_lesson_checkpointed(course, mod_name, lesson)
        else:
            self._record_failed_item(course, mod_name, lesson)
            self.failed_count += 1
            self._bump_course_progress("video", False)

    def _recheck_lesson_item(
        self,
        page: Page,
        course: DiscoveredCourse,
        module_name: str,
        lesson: DiscoveredLesson,
    ) -> tuple[bool, bool]:
        if lesson.is_video:
            self.current_course = course.title
            self.current_module = module_name
            self.current_lesson = lesson.title
            if self._complete_video_lesson(page, lesson.url, lesson.title):
                self._completion_succeeded_urls.add(lesson.url)
                self._clear_failed_item(lesson.url)
                self._bump_course_progress("video", True)
                return True, True
            self._record_failed_item(course, module_name, lesson)
            return True, False
        if is_completable_non_video(lesson.content_type, lesson.title, lesson.url):
            self.current_course = course.title
            self.current_module = module_name
            self.current_lesson = lesson.title
            if self._complete_reading_or_dialogue(page, lesson.url, lesson.title):
                self.readings_completed_count += 1
                self._completion_succeeded_urls.add(lesson.url)
                self._clear_failed_item(lesson.url)
                self._bump_course_progress("reading", True)
                return True, True
            self._record_failed_item(course, module_name, lesson)
            return True, False
        return False, False

    def _run_final_verification_pass(self, course_queue: list[DiscoveredCourse]) -> None:
        """Run one end-to-end live verification pass across all courses after completion."""
        if not self._auto_complete_videos or self._stop_event.is_set() or not course_queue:
            return
        self._emit(f"All courses finished; running final verification pass across {len(course_queue)} course(s)...")
        self._save_checkpoint_snapshot(phase="final_verify")
        for course in course_queue:
            while self._pause_event.is_set() and not self._stop_event.is_set():
                time.sleep(0.5)
            if self._stop_event.is_set():
                break
            course_key = self._course_checkpoint_key(course)
            slug = _extract_course_slug(course.url)
            if (
                course_key in self._resumed_verified_course_keys
                or getattr(course, "is_completed", False)
                or (
                    course.title not in self._visited_course_titles
                    and slug
                    and hasattr(self.db, "is_course_completed_cached")
                    and self.db.is_course_completed_cached(slug)
                )
            ):
                self._emit(f"Final verify: already 100% completed in history, skipping {course.title}.")
                continue
            self.current_course = course.title
            self.current_module = "Final Verification"
            self.current_lesson = "Checking live status"
            self._set_course_stats(course.title, "Final Verify")
            self._emit_course_stats(status="Final Verify", eta_override="--")
            still_incomplete = self._recheck_course_completion(course, ignore_in_memory_cache=True)
            if self._stop_event.is_set():
                break
            if still_incomplete < 0:
                self._had_scan_or_verify_error = True
                if hasattr(self, "_check_internet") and not self._check_internet(timeout=2.0):
                    self._emit("Offline detected during final verification; pausing until internet returns.")
                    self._pause_event.set()
            if still_incomplete >= 0:
                self._resumed_verified_course_keys.add(course_key)
                self._save_checkpoint_snapshot(
                    course_title=course.title,
                    course_url=course.url,
                    module_name="Final Verification",
                    phase="final_verify",
                )
            verify_status = (
                "Verify Error"
                if still_incomplete < 0
                else ("Verified 100%" if still_incomplete == 0 else f"Verify ({still_incomplete} left)")
            )
            self._emit_course_stats(status=verify_status, eta_override="0s")
            slug = _extract_course_slug(course.url)
            if still_incomplete == 0 and slug:
                self._record_completed_course_history(course, slug)
        if not self._stop_event.is_set():
            self._emit("Final verification pass completed across all courses.")

    def _ensure_course_fully_completed(
        self,
        course: DiscoveredCourse,
        max_passes: int = 3,
        *,
        ignore_in_memory_cache: bool = False,
    ) -> int:
        """Stay on the current course and recheck until 0 incomplete items remain or no progress is made."""
        prev_incomplete: int | None = None
        last_result = 0
        for pass_num in range(1, max_passes + 1):
            if self._stop_event.is_set():
                return last_result
            res = self._recheck_course_completion(
                course,
                ignore_in_memory_cache=(ignore_in_memory_cache if pass_num == 1 else False),
            )
            if not isinstance(res, int):
                return last_result
            last_result = res
            if res <= 0:
                return res
            if getattr(self, "_last_recheck_completed", 1) == 0:
                self._emit(
                    f"Course '{course.title}' made no further progress ({res} uncompletable/locked item(s) left); moving on cleanly."
                )
                return res
            if prev_incomplete is not None and res >= prev_incomplete:
                self._emit(
                    f"Course '{course.title}' still has {res} uncompletable/locked item(s) "
                    f"after pass {pass_num}; moving on cleanly."
                )
                return res
            prev_incomplete = res
            if pass_num < max_passes and not self._stop_event.is_set():
                self._emit(
                    f"Course '{course.title}' still has {res} incomplete item(s); "
                    f"staying on this course (pass {pass_num + 1}/{max_passes}) before moving on..."
                )
        return last_result

    def _recheck_course_completion(
        self, course: DiscoveredCourse, *, ignore_in_memory_cache: bool = False
    ) -> int:
        """Run a single end-of-course rescan pass to catch skipped/incomplete videos and readings."""
        if not self._auto_complete_videos or self._stop_event.is_set():
            return 0
        try:
            page = self.session.open_browser()
        except Exception as exc:
            self._emit(f"Course re-check could not open browser for {course.title}: {exc}")
            return -1

        self._emit(f"Re-checking completion for missed items: {course.title}")
        try:
            rescanned_modules = self._discover_modules_for_recheck(page, course.url)
        except Exception as exc:
            if (
                "has been closed" in str(exc).lower()
                or "targetclosederror" in type(exc).__name__.lower()
            ):
                self._emit(f"Browser closed during re-check for {course.title}; stopping run cleanly.")
                self._stop_event.set()
            else:
                self._emit(f"Course re-check scan failed for {course.title}: {exc}")
            return -1

        checked_urls: set[str] = set()
        retried_count = 0
        completed_on_recheck = 0
        still_incomplete = 0

        for module in rescanned_modules:
            if self._stop_event.is_set():
                return still_incomplete
            for lesson in module.lessons:
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.5)
                if self._stop_event.is_set():
                    return still_incomplete
                if lesson.url in checked_urls:
                    continue
                checked_urls.add(lesson.url)

                if lesson.is_completed or (
                    not ignore_in_memory_cache and lesson.url in self._completion_succeeded_urls
                ):
                    self._clear_failed_item(lesson.url, reset_streak=False)
                    continue
                if is_graded_or_quiz(lesson.content_type, lesson.title, lesson.url):
                    continue

                retried, completed_ok = self._recheck_lesson_item(page, course, module.name, lesson)
                if retried:
                    retried_count += 1
                    if completed_ok:
                        completed_on_recheck += 1
                    elif lesson.url not in getattr(self, "_locked_item_urls", set()):
                        # Do not count items locked behind manual graded quizzes as uncompleted automation work
                        still_incomplete += 1

        self._last_recheck_completed = completed_on_recheck
        self.current_lesson = "Idle"
        self._emit(
            f"Re-check finished for {course.title}: retried {retried_count} incomplete item(s), "
            f"completed {completed_on_recheck}, still incomplete {still_incomplete}."
        )
        return still_incomplete
