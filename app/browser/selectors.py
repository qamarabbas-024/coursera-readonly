"""Centralized Coursera DOM selectors and selector builder helpers."""

from __future__ import annotations

# Course & curriculum discovery selectors
ITEM_LINK_SELECTOR = (
    "a[href*='/lecture/'], a[href*='/supplement/'], a[href*='/exam/'], "
    "a[href*='/assignment-submission/'], a[href*='/quiz/'], a[href*='/practice-quiz/'], "
    "a[href*='/coach/'], a[href*='/dialogue/'], a[href*='/roleplay/'], a[href*='/role-play/'], "
    "a[href*='/ungradedWidget/'], a[href*='/ungraded-widget/'], a[href*='/ungradedLargeText/'], "
    "a[href*='/ungradedLti/'], a[href*='/gradedLti/'], a[href*='/staffGraded/'], "
    "a[href*='/ungradedLab/'], a[href*='/graded-lab/'], a[href*='/lab/'], "
    "a[href*='/notebook/'], a[href*='/discussionPrompt/'], a[href*='/gradedLargeText/'], "
    "a[href*='/team/'], a[href*='/peer/'], "
    "a[href*='/programming/'], a[href*='/discussions/']"
)
MODULE_CONTENT_WAIT_SELECTOR = (
    "a[href*='/lecture/'], a[href*='/supplement/'], "
    "a[href*='/ungradedWidget/'], a[href*='/ungraded-widget/'], "
    "a[href*='/ungradedLti/'], a[href*='/coach/'], "
    "a[href*='/dialogue/'], a[href*='/roleplay/'], a[href*='/role-play/']"
)
COURSE_LINK_SELECTOR = "a[href*='/learn/']"
MY_LEARNING_MAIN_COURSE_LINK_SELECTOR = "main a[href*='/learn/'], [role='main'] a[href*='/learn/']"
MY_LEARNING_CARD_LINK_SELECTOR = (
    "a[href*='/learn/'], a[href*='/specializations/'], a[href*='/professional-certificates/']"
)
MY_LEARNING_NEXT_PAGE_SELECTOR = (
    "nav[aria-label*='pagination' i] button[aria-label*='next' i]:visible, "
    "nav[aria-label*='pagination' i] a[aria-label*='next' i]:visible, "
    "[data-testid*='pagination' i] button[aria-label*='next' i]:visible, "
    "button[aria-label='Next Page' i]:visible, "
    "button[aria-label='Go to next page' i]:visible, "
    "a[aria-label='Next Page' i]:visible"
)
MODULE_WEEK_LINK_SELECTOR = "a[href*='/home/module/'], a[href*='/home/week/']"
LECTURE_LINK_SELECTOR = "a[href*='/lecture/']"
ENROLLED_CONTENT_LINK_SELECTOR = "a[href*='/lecture/'], a[href*='/supplement/']"
SPECIALIZATION_LINK_SELECTOR = (
    "a[href*='/specializations/'], a[href*='/professional-certificates/']"
)
SPEC_EXPAND_BUTTON_SELECTOR = (
    "button:has-text('Show more'):visible, "
    "button:has-text('Show all'):visible, "
    "button:has-text('View all courses'):visible, "
    "button:has-text('See all courses'):visible"
)
SPEC_SCOPED_COURSE_LINK_SELECTOR = (
    "#courses a[href*='/learn/'], "
    "[data-testid*='course'] a[href*='/learn/'], "
    "section:has(h2:has-text('Courses')) a[href*='/learn/']"
)
PAGE_HEADING_SELECTOR = "h1"

# Free/sponsored enrollment selectors
ENROLL_WAIT_SELECTOR = (
    "a[href*='/lecture/'], a[href*='/supplement/'], "
    "[data-e2e='EnrollButton']:visible, "
    "button:has-text('Enroll for Free'):visible, "
    "button:has-text('Join for Free'):visible, "
    "button:has-text('Enroll'):visible, "
    "[role='button']:has-text('Enroll'):visible, "
    "a:has-text('Enroll for Free'):visible, "
    "button:has-text('Go to course'):visible"
)
GO_TO_COURSE_BUTTON_SELECTOR = "button:has-text('Go to course'):visible"
ENROLL_BUTTON_SELECTOR = (
    "[data-e2e='EnrollButton']:visible, "
    "button:has-text('Enroll for Free'):visible, "
    "button:has-text('Join for Free'):visible, "
    "button:has-text('Enroll'):visible, "
    "[role='button']:has-text('Enroll'):visible, "
    "a:has-text('Enroll for Free'):visible"
)
DIALOG_MODAL_SELECTOR = "[role='dialog']:visible, [role='alertdialog']:visible"
MODAL_ENROLL_CONFIRM_SELECTOR = (
    "button:has-text('Go to course'):visible, "
    "button:has-text('Start learning'):visible, "
    "button:has-text('Enroll for Free'):visible, "
    "button:has-text('Join for Free'):visible, "
    "button:has-text('Enroll'):visible, "
    "button:has-text('Continue'):visible"
)

# Authenticated session detection
LOGGED_IN_HEADER_SELECTOR = (
    "[data-testid='header-profile-button'], "
    "[data-e2e='header-profile'], "
    "button[aria-label*='Profile' i], "
    "button[aria-label*='Account' i], "
    "[data-e2e='my-learning-page']"
)
SIGN_IN_CTA_SELECTOR = (
    "[data-e2e='header-login-button']:visible, "
    "[data-testid='header-login-button']:visible, "
    "[data-e2e='header-signup-button']:visible, "
    "header a:text-is('Log In'):visible, "
    "header button:text-is('Log In'):visible, "
    "header a:text-is('Sign In'):visible, "
    "header button:text-is('Sign In'):visible, "
    "header a:text-is('Join for Free'):visible, "
    "header button:text-is('Join for Free'):visible, "
    "[role='dialog'] a:text-is('Log In'):visible, "
    "[role='dialog'] button:text-is('Log In'):visible, "
    "[role='dialog'] button:text-is('Sign In'):visible, "
    "a[href*='authMode=login']:visible, "
    "a[href*='authMode=signup']:visible"
)

# Lesson player & modal selectors
VIDEO_SELECTOR = "video"
VIDEO_SKIP_CONTINUE_CONTAINER_SELECTOR = (
    "[data-testid='video-player'], .video-js, .rc-VideoPlayer, .rc-InVideoQuiz"
)
VIDEO_PLAY_BUTTON_SELECTOR = (
    "[data-testid='playToggle']:visible, "
    "button[aria-label='Play']:visible, "
    ".vjs-big-play-button:visible"
)
BLOCKING_MODAL_SELECTOR = ".cds-Modal-container:visible, [role='dialog']:visible"
MODAL_DISMISS_BUTTON_SELECTOR = (
    "button[aria-label='Close' i]:visible, "
    "button[aria-label='Dismiss' i]:visible, "
    "button:text-is('Close'):visible, "
    "button:text-is('Not now'):visible, "
    "button:text-is('Maybe later'):visible, "
    "button:text-is('Skip'):visible, "
    "button:text-is('Got it'):visible, "
    "button:text-is('No thanks'):visible"
)

# Ungraded LTI / app item selectors
UNGRADED_APP_WAIT_SELECTOR = (
    "input[type='checkbox'], label:has-text('I agree'), "
    "button:has-text('Launch App'):visible, button:has-text('Launch app'):visible"
)
UNGRADED_APP_RELOAD_WAIT_SELECTOR = (
    "input[type='checkbox'], button:has-text('Launch App'):visible, "
    "button:has-text('Launch app'):visible"
)
UNGRADED_APP_CHECKBOX_SELECTOR = "input[type='checkbox']"
UNGRADED_APP_MAIN_CHECKBOX_SELECTOR = (
    "main input[type='checkbox'], [role='main'] input[type='checkbox']"
)
UNGRADED_APP_AGREE_LABEL_SELECTOR = "label:has-text('I agree')"
UNGRADED_APP_AGREE_LABEL_VISIBLE_SELECTOR = "label:has-text('I agree'):visible"
UNGRADED_APP_LAUNCH_BUTTON_SELECTOR = (
    "button:has-text('Launch App'):visible, button:has-text('Launch app'):visible"
)

# Coach, dialogue, and role-play item selectors
COACH_DIALOGUE_WAIT_SELECTOR = (
    "button:has-text('Start Dialogue'):visible, "
    "button:has-text('Start activity'):visible, "
    "button:has-text('Resume activity'):visible, "
    "button:has-text('Start Role Play'):visible, "
    "button:has-text('Start role play'):visible, "
    "button:has-text('Join voice chat'):visible, "
    "button:text-is('Join'):visible, "
    "button:has-text('Join Role Play'):visible, "
    "button:has-text('End Dialogue'):visible, "
    "button:has-text('End Role Play'):visible, "
    "button:has-text('End role play'):visible, "
    "button:text-is('End'):visible, "
    "button:has-text('Yes, end the Dialogue'):visible, "
    "button:has-text('Yes, end the Role Play'):visible, "
    "button:has-text('Yes, end this role play'):visible, "
    "button:has-text('Try again'):visible, "
    "[data-testid='mark-complete']:visible"
)
COACH_DIALOGUE_RELOAD_WAIT_SELECTOR = (
    "button:has-text('Start Dialogue'):visible, "
    "button:has-text('Start activity'):visible, "
    "button:has-text('Resume activity'):visible, "
    "button:has-text('Start Role Play'):visible, "
    "button:has-text('Start role play'):visible, "
    "button:has-text('Join voice chat'):visible, "
    "button:text-is('Join'):visible, "
    "button:has-text('End Dialogue'):visible, "
    "button:has-text('End Role Play'):visible, "
    "button:text-is('End'):visible, "
    "button:has-text('Try again'):visible"
)
COACH_TRY_AGAIN_BUTTON_SELECTOR = "button:has-text('Try again'):visible"
COACH_START_DIALOGUE_BUTTON_SELECTOR = (
    "button:has-text('Start Dialogue'):visible, "
    "button:has-text('Start activity'):visible, "
    "button:has-text('Resume activity'):visible, "
    "button:has-text('Start Role Play'):visible, "
    "button:has-text('Start role play'):visible"
)
COACH_JOIN_BUTTON_SELECTOR = (
    "button:has-text('Use text chat'):visible, "
    "button:has-text('Join voice chat'):visible, "
    "button:text-is('Join'):visible, "
    "button:has-text('Join Role Play'):visible, "
    "button:has-text('Join role play'):visible"
)
COACH_END_DIALOGUE_BUTTON_SELECTOR = (
    "button:has-text('End Dialogue'):visible, "
    "[aria-label='End Dialogue']:visible, "
    "button:has-text('End Role Play'):visible, "
    "button:has-text('End role play'):visible, "
    "[aria-label='End Role Play']:visible, "
    "[aria-label='End']:visible, "
    "button:text-is('End'):visible, "
    "[role='button']:text-is('End'):visible, "
    "button:text-is('Exit'):visible"
)
COACH_CONFIRM_END_BUTTON_SELECTOR = (
    "button:has-text('Yes, end the Dialogue'):visible, "
    "button:has-text('Yes, end dialogue'):visible, "
    "button:has-text('Yes, end the Role Play'):visible, "
    "button:has-text('Yes, end the role play'):visible, "
    "button:has-text('Yes, end this role play'):visible, "
    "button:has-text('Yes, end role play'):visible"
)

# Optional / ungraded discussion prompt selectors
DISCUSSION_WAIT_SELECTOR = (
    "main :text('Response submitted'), "
    "[role='main'] :text('Response submitted'), "
    "main [contenteditable='true'], "
    "[role='main'] [contenteditable='true'], "
    "main textarea, "
    "[role='main'] textarea, "
    "button:text-is('Reply'):visible"
)
DISCUSSION_SUBMITTED_SELECTOR = (
    "main :text('Response submitted'):visible, "
    "[role='main'] :text('Response submitted'):visible, "
    "main :text('Your response has been submitted'):visible, "
    "[role='main'] :text('Your response has been submitted'):visible"
)
DISCUSSION_INPUT_SELECTOR = (
    "main [contenteditable='true']:visible, "
    "[role='main'] [contenteditable='true']:visible, "
    "main textarea[placeholder*='response' i]:visible, "
    "[role='main'] textarea[placeholder*='response' i]:visible, "
    "main textarea:visible, "
    "[role='main'] textarea:visible"
)
DISCUSSION_REPLY_BUTTON_SELECTOR = (
    "main button:text-is('Reply'):visible, "
    "[role='main'] button:text-is('Reply'):visible, "
    "main [role='button']:text-is('Reply'):visible, "
    "[role='main'] [role='button']:text-is('Reply'):visible"
)

# Reading item selectors
# Do NOT include "Go to next item" in READING_WAIT_SELECTOR: Coursera renders a persistent
# floating "Go to next item ->" button while /ungradedWidget/ is still a loading spinner.
READING_WAIT_SELECTOR = (
    "[data-testid='mark-complete'], "
    "button:has-text('Mark as completed'), "
    "button:has-text('Mark as complete'), "
    "button:has-text('Mark as done'), "
    "[role='button']:has-text('Mark as completed'), "
    "[role='button']:has-text('Mark as done'), "
    "button:has-text('Got it'), "
    "main :text-is('Completed')"
)
READING_ALREADY_DONE_SELECTOR = (
    "button:text-is('Completed'):visible, "
    "[data-testid='mark-complete'][aria-pressed='true'], "
    "main span:text-is('Completed'):visible, "
    "main div:text-is('Completed'):visible, "
    "[role='main'] span:text-is('Completed'):visible, "
    "[role='main'] div:text-is('Completed'):visible"
)
READING_MARK_COMPLETE_SELECTOR = (
    "[data-testid='mark-complete']:visible, "
    "button:has-text('Mark as completed'):visible, "
    "button:has-text('Mark as complete'):visible, "
    "button:has-text('Mark as done'):visible, "
    "[role='button']:has-text('Mark as completed'):visible, "
    "[role='button']:has-text('Mark as done'):visible"
)
READING_MAIN_MARK_COMPLETE_SELECTOR = (
    "main [data-testid='mark-complete']:visible, "
    "[role='main'] [data-testid='mark-complete']:visible, "
    "main button:has-text('Mark as completed'):visible, "
    "[role='main'] button:has-text('Mark as completed'):visible, "
    "main button:has-text('Mark as complete'):visible, "
    "[role='main'] button:has-text('Mark as complete'):visible, "
    "main button:has-text('Mark as done'):visible, "
    "[role='main'] button:has-text('Mark as done'):visible, "
    "main [role='button']:has-text('Mark as completed'):visible, "
    "[role='main'] [role='button']:has-text('Mark as done'):visible"
)

# Official Files / Downloads panel selectors
FILES_PANEL_SELECTORS: tuple[tuple[str, str, int], ...] = (
    (
        "Files",
        "button:text-is('Files'):visible, [role='tab']:text-is('Files'):visible, "
        "a:text-is('Files'):visible, [aria-label='Files']:visible, [title='Files']:visible",
        10000,
    ),
    (
        "Downloads",
        "button:text-is('Downloads'):visible, [role='tab']:text-is('Downloads'):visible, "
        "a:text-is('Downloads'):visible, [aria-label='Downloads']:visible, "
        "[title='Downloads']:visible",
        3000,
    ),
)
DOWNLOADS_OR_FILES_TAB_SELECTOR = ", ".join(sel for _, sel, _ in FILES_PANEL_SELECTORS)
LECTURE_TAB_BAR_READY_SELECTOR = (
    "button:text-is('Files'):visible, [role='tab']:text-is('Files'):visible, "
    "button:text-is('Downloads'):visible, [role='tab']:text-is('Downloads'):visible, "
    "button:text-is('Transcript'):visible, [role='tab']:text-is('Transcript'):visible, "
    "button:text-is('Notes'):visible, [role='tab']:text-is('Notes'):visible"
)
LECTURE_VIDEO_LINK_WAIT_SELECTOR = (
    "a[href*='.mp4']:visible, a:has-text('Lecture Video'):visible, "
    "[role='link']:has-text('Lecture Video'):visible, "
    "button:has-text('Lecture Video'):visible, "
    "[role='button']:has-text('Lecture Video'):visible"
)
OFFICIAL_DOWNLOAD_FAST_LINKS_SELECTOR = (
    "a[download], a[data-track-component='download_video'], "
    "a[href*='.mp4'], a:has-text('Lecture Video'), "
    "a[aria-label*='Download' i], a[title*='Download' i], "
    "button[aria-label*='Download' i], button[title*='Download' i], "
    "[role='button'][aria-label*='Download' i], [role='button'][title*='Download' i]"
)
GENERIC_BUTTON_SELECTOR = "button, [role='button']"


def module_link_selector(target_path: str) -> str:
    """Return a CSS selector matching a Coursera module/week link by path."""
    return f"a[href*='{target_path}']"


def lesson_outline_link_selector(fragment: str) -> str:
    """Return a CSS selector matching a visible lesson link in the course outline."""
    return f"a[href*='{fragment}']:visible"
