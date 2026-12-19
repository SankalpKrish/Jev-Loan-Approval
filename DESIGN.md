# Auditr frontend design

Mode: Operate. Direction: a quiet, daylight reviewer workspace with a pale sage navigation surface, white content surfaces and restrained teal actions. Task clarity and truthful system states take priority over decoration. No visual comps have been approved.

Tokens are defined in `src/jevloan/api/static/app.css`: ink #202d2b; secondary text #62716c; accent #176456; active accent #104b40; canvas #f7f9f8; surface #ffffff; divider #e3e9e5; tint #eaf3ee. The sidebar background is #f0f4f1. Main panels use 12px radii and borders; inputs and buttons use 6–7px radii. Warning, danger and success states always carry text labels. Typography uses Segoe UI followed by the platform UI sans, a pixel-based size scale, tabular data numerals and moderate heading tracking.

The shared Jinja base owns navigation, runtime indicator and advisory footer. Desktop uses a 248px sidebar and a two-column case view. At 1150px and below the sidebar narrows to 218px and application records change from three to two columns. At 850px and below navigation becomes a toggleable drawer and case panels stack. At 550px and below application records use one column. Dense evidence tables scroll within their panels without widening the page.

Keyboard focus, a skip link, explicit form labels, reduced motion, asynchronous error feedback, loading controls, empty states and CSV formula escaping are part of the component contract. All data is backed by the current book, queue, audit and health APIs. No remote fonts, image assets or frontend build step are required.
