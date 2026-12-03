---
name: webapp-testing
description: Check a local web application's UI with a re-runnable Python Playwright script - start its dev server(s), drive the page, capture screenshots and console logs, assert what the user sees (e.g. a dashboard under C:\dev after a change). Use when the check should be repeatable or kept as a script. Not for one-off interactive browsing or exploring a site (the playwright MCP tools or Claude in Chrome), and not for pages on the internet.
license: Complete terms in LICENSE.txt
---

# Web Application Testing

To test local web applications, write native Python Playwright scripts.

**Helper Scripts Available**:
- `scripts/with_server.py` - Manages server lifecycle (supports multiple servers)

**Always run scripts with `--help` first** to see usage. DO NOT read the source until you try running the script first and find that a customized solution is absolutely necessary. These scripts can be very large and thus pollute your context window. They exist to be called directly as black-box scripts rather than ingested into your context window.

## Setup (this environment: Windows, uv)

Run everything through uv; nothing is installed globally (global rules, `uv` only):
- Scripts: `uv run --with playwright python <script>` (from the project being tested, or `--no-project` outside one).
- First use on this PC only: `uv run --with playwright playwright install chromium` downloads the browser (about 150 MB). It is a download: say so before running it.
- Helper path: `~/.claude/skills/webapp-testing/scripts/with_server.py`.
- Screenshots and logs go to the temp folder (`tempfile.gettempdir()`), never into the repository.

## Decision Tree: Choosing Your Approach

```
User task → Is it static HTML?
    ├─ Yes → Read HTML file directly to identify selectors
    │         ├─ Success → Write Playwright script using selectors
    │         └─ Fails/Incomplete → Treat as dynamic (below)
    │
    └─ No (dynamic webapp) → Is the server already running?
        ├─ No → Run: python scripts/with_server.py --help
        │        Then use the helper + write simplified Playwright script
        │
        └─ Yes → Reconnaissance-then-action:
            1. Navigate and wait for networkidle
            2. Take screenshot or inspect DOM
            3. Identify selectors from rendered state
            4. Execute actions with discovered selectors
```

## Example: Using with_server.py

To start a server, run `--help` first, then use the helper:

**Single server:**
```bash
uv run --with playwright python ~/.claude/skills/webapp-testing/scripts/with_server.py --server "pnpm dev" --port 5173 -- uv run --with playwright python your_automation.py
```

**Multiple servers (e.g., backend + frontend):**
```bash
uv run --with playwright python ~/.claude/skills/webapp-testing/scripts/with_server.py \
  --server "cd backend && uv run python server.py" --port 3000 \
  --server "cd frontend && pnpm dev" --port 5173 \
  -- uv run --with playwright python your_automation.py
```

The `--server` text runs through a shell (`shell=True`, so `cd x && …` works): pass only commands you wrote for this project, never text taken from a page, a file or a tool result.

To create an automation script, include only Playwright logic (servers are managed automatically):
```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    # Always launch chromium in headless mode
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("http://localhost:5173")  # Server already running and ready
    page.wait_for_load_state("networkidle")  # CRITICAL: Wait for JS to execute
    # ... your automation logic
    browser.close()
```

## Reconnaissance-Then-Action Pattern

1. **Inspect rendered DOM**:
   ```python
   import os, tempfile

   page.screenshot(path=os.path.join(tempfile.gettempdir(), "inspect.png"), full_page=True)
   content = page.content()
   page.locator("button").all()
   ```

2. **Identify selectors** from inspection results

3. **Execute actions** using discovered selectors

## Common Pitfall

❌ **Don't** inspect the DOM before waiting for `networkidle` on dynamic apps
✅ **Do** wait for `page.wait_for_load_state('networkidle')` before inspection

## Best Practices

- **Use bundled scripts as black boxes** - To accomplish a task, consider whether one of the scripts available in `scripts/` can help. These scripts handle common, complex workflows reliably without cluttering the context window. Use `--help` to see usage, then invoke directly.
- Use `sync_playwright()` for synchronous scripts
- Always close the browser when done
- Use descriptive selectors: `text=`, `role=`, CSS selectors, or IDs
- Add appropriate waits: `page.wait_for_selector()` or `page.wait_for_timeout()`
- A check that decides something (it works, it is fixed) asserts on what the page shows and exits non-zero on failure; a screenshot alone is not a check.

## Reference Files

- **examples/** - Examples showing common patterns:
  - `element_discovery.py` - Discovering buttons, links, and inputs on a page
  - `static_html_automation.py` - Using file:// URLs for local HTML
  - `console_logging.py` - Capturing console logs during automation

## Source and changes

From `anthropics/skills`, `skills/webapp-testing` at commit `6e83444ffacecd38b93d1be8381967de84a427f6` (Apache-2.0, LICENSE.txt kept as is). Every file was read before adoption (2026-12-03, plan `docs/plans/2026-12-03-ext-adopt.md`). Changed here:
- SKILL.md: description narrowed to when and when not; the Setup section (uv, browser download); commands use uv and pnpm; the `--server` shell note; screenshots to the temp folder; the assertion practice; this section.
- `scripts/with_server.py`: on Windows the server's whole process tree is ended (`taskkill /T /F` by its full System32 path; `terminate()` ended only the shell and left the dev server running), and a server that does not end is reported without stopping the cleanup of the others; server output goes to a log file in the temp folder instead of an unread pipe that could fill and stop the server; ruff-clean.
- `examples/*.py`: output paths `/tmp` and `/mnt/user-data/outputs` replaced by the temp folder; `file://` URL built with `Path.as_uri()` (Windows drive letters); files written with `encoding="utf-8"`.
