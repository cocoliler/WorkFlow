"""Generate-app frontend design guidance shared by planning/execution prompts.

The delivered Python Web app is a real product surface, not a developer console.
Guidance is deliberately concrete so a code-generating agent produces a coherent,
accessible, responsive UI from the signed requirements instead of dumping JSON.
"""

FRONTEND_DESIGN_GUIDANCE = (
    "Build the delivered application's user interface as a complete, polished product page, not a developer console. "
    "Derive the page title, sections, field labels, actions and result wording from the signed requirements and the "
    "frozen engineering contract; translate request fields into real business controls (text, number, date, select, "
    "textarea) with visible <label for> elements, sensible input types, placeholders and validation hints. "
    "Visual system: use CSS custom properties and a restrained light theme with a soft neutral canvas, white cards, "
    "clear ink/muted text, one confident accent color, subtle borders/radius/shadow, an 8px spacing rhythm, readable "
    "system font stack and a 68-character text measure. Layout: a compact header with product name and short context, "
    "a centered responsive main area with a two-column workspace on desktop (input/actions panel and result/list "
    "panel) that stacks cleanly below 760px; never cause horizontal scrolling. "
    "Feedback: every request shows loading/disabled state, clear Chinese success confirmation, human-readable error "
    "messages for network/HTTP/business errors, and friendly empty states; render results as structured cards, "
    "key-value summaries, status badges, tables or lists instead of raw JSON or code, and keep raw JSON at most in a "
    "collapsed secondary details element. "
    "Accessibility and interaction: semantic landmarks (header/main/section), heading hierarchy, keyboard-operable "
    "controls, :focus-visible outlines, aria-live for status updates, sufficient contrast, large touch targets, and "
    "submit on Enter. Security and offline constraints: keep everything in one self-contained HTML file with inline "
    "CSS and JavaScript, no external assets/fonts/libraries/CDNs, no network calls other than POST /api/action, "
    "escape any server-provided text before insertion, and preserve form id=app. If an engineering contract lists "
    "API operations, keep its field names, status values and ownership, but transport every browser action through "
    "POST /api/action JSON requests. "
    "Read the frozen prior-frontend.html input if present and retain its established interface, accessibility and "
    "behavior while implementing the signed scope. Use write_and_submit for the HTML deliverable."
)
