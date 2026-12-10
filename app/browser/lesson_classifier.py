"""Lesson classification logic for Coursera course items."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

SKIP_KEYWORDS = (
    "reading",
    "article",
    "quiz",
    "exam",
    "test",
    "assignment",
    "programming",
    "peer",
    "lab",
    "notebook",
    "discussion",
    "forum",
    "prompt",
    "survey",
    "honors",
    "practice",
)

GRADED_OR_QUIZ_KEYWORDS = (
    "quiz",
    "exam",
    "test",
    "assignment",
    "programming",
    "peer",
    "lab",
    "notebook",
    "discussion",
    "forum",
    "prompt",
    "survey",
    "honors",
    "practice",
)

VIDEO_KEYWORDS = (
    "video",
    "lecture",
    "watch",
    "min",  # e.g. "Video: 5 min"
)

VIDEO_TYPES = ("lecture",)

COMPLETABLE_UNGRADED_TYPES = (
    "supplement",
    "dialogue",
    "coach",
    "roleplay",
    "role-play",
    "ungradedwidget",
    "ungradedlargetext",
    "ungraded-widget",
    "ungradedlti",
)

GRADED_OR_QUIZ_TYPES = (
    "exam",
    "quiz",
    "practice-quiz",
    "assignment-submission",
    "peer",
    "programming",
    "staffgraded",
    "gradedlargetext",
    "gradedlti",
    "discussion",
    "discussions",
    "discussionprompt",
    "team",
    "notebook",
    "ungradedlab",
    "graded-lab",
    "lab",
)

_KNOWN_URL_TYPES = set(VIDEO_TYPES) | set(COMPLETABLE_UNGRADED_TYPES) | set(GRADED_OR_QUIZ_TYPES)


def item_type_from_href(href: str) -> str:
    """Return normalized Coursera curriculum item type segment from a URL or path."""
    path = urlsplit(href or "").path.lower().strip("/")
    if not path:
        return ""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "learn" and parts[2] in _KNOWN_URL_TYPES:
        return parts[2]
    if (
        len(parts) >= 5
        and parts[0] in {"programs", "organizations"}
        and parts[2] == "learn"
        and parts[4] in _KNOWN_URL_TYPES
    ):
        return parts[4]
    return ""


def is_graded_or_quiz(content_type: str, title: str = "", href: str = "") -> bool:
    """Return True for graded assessments, quizzes, labs, peer reviews, and discussions."""
    item_type = item_type_from_href(href)
    if item_type in GRADED_OR_QUIZ_TYPES:
        return True
    lower_type = (content_type or "").lower()
    if item_type in VIDEO_TYPES:
        return False
    lower_combined = f"{content_type} {title}".lower()
    if item_type in COMPLETABLE_UNGRADED_TYPES:
        return bool(
            re.search(r"\bgraded\b", lower_type)
            or (not lower_type and re.search(r"\bgraded\b", lower_combined))
        )

    if any(kw in lower_type for kw in GRADED_OR_QUIZ_KEYWORDS) or re.search(r"\bgraded\b", lower_type):
        return True
    if not lower_type and (
        any(kw in lower_combined for kw in GRADED_OR_QUIZ_KEYWORDS)
        or re.search(r"\bgraded\b", lower_combined)
    ):
        return True
    return False


def is_completable_non_video(content_type: str, title: str = "", href: str = "") -> bool:
    """Return True for ungraded readings, dialogues, coach items, ungraded widgets, and ungraded apps."""
    if is_graded_or_quiz(content_type, title, href):
        return False
    item_type = item_type_from_href(href)
    if item_type in VIDEO_TYPES or item_type in GRADED_OR_QUIZ_TYPES:
        return False
    if item_type in COMPLETABLE_UNGRADED_TYPES:
        return True

    lower_type = (content_type or "").lower()
    return any(
        kw in lower_type
        for kw in (
            "reading",
            "article",
            "dialogue",
            "coach",
            "role play",
            "roleplay",
            "widget",
            "ungraded app",
            "ungraded plugin",
        )
    )


def is_video_lesson(content_type: str, title: str = "", href: str = "") -> bool:
    """
    Classify whether a Coursera curriculum item is a video lesson.
    Checks the canonical URL item type first so video titles containing
    assessment words (e.g. 'Quiz overview') are not misclassified.
    """
    item_type = item_type_from_href(href)
    if item_type in VIDEO_TYPES:
        return True
    if item_type in COMPLETABLE_UNGRADED_TYPES or item_type in GRADED_OR_QUIZ_TYPES:
        return False

    lower_type = (content_type or "").lower()
    for kw in SKIP_KEYWORDS:
        if kw in lower_type:
            return False

    for kw in VIDEO_KEYWORDS:
        if kw in lower_type:
            return True

    return False
