"""MCP server exposing browser automation, script execution, and file access to agents.

SECURITY WARNING: the run_python/run_shell tools give any connected agent full
code-execution privileges on this machine, and read_file/list_dir can expose
secrets (e.g. .env). They are gated behind MCP_ALLOW_EXEC=1 in the environment
so they are off by default. Only run this server locally over stdio, never
expose it over a network, and only connect trusted MCP clients to it. Note
that enabling MCP_ALLOW_EXEC lets an agent bypass the assignment-edit
restriction below via raw HTTP requests, so keep it disabled unless needed.
"""
import os
import json
import re
import subprocess
import sys
from urllib.parse import urljoin, urlparse

import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
from cwl import CWL_login, bring_to_front, default_headless, get_driver, relaunch  # noqa: E402

load_dotenv()

EXEC_ENABLED = os.getenv("MCP_ALLOW_EXEC") == "1"

# Resolve relative file paths against the project root, not the MCP client's launch cwd
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
LINKS_FILE = os.path.join(PROJECT_ROOT, "links.json")
# Files downloaded via download_file() (e.g. a Canvas syllabus) land here, so the agent
# can read them afterwards with read_file/read_pdf/list_dir.
MCP_FILES_DIR = os.path.join(PROJECT_ROOT, "mcp-files")


def _resolve_path(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(PROJECT_ROOT, path)


def _safe_filename(name: str) -> str:
    """Strip any directory components and characters invalid on Windows, so a filename
    derived from a URL or Content-Disposition header can't escape MCP_FILES_DIR."""
    name = os.path.basename((name or "").strip().replace("\\", "/"))
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    return name or "download"


def _load_links() -> dict:
    if os.path.exists(LINKS_FILE):
        with open(LINKS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_links(links: dict) -> None:
    with open(LINKS_FILE, "w", encoding="utf-8") as f:
        json.dump(links, f, indent=2)


# Known UBC platforms, usable by short name with open_platform()
PLATFORMS = {
    "webwork": "https://webwork.elearning.ubc.ca/webwork2",
    "canvas": "https://canvas.ubc.ca",
    "brightspace": "https://ubc.brightspace.com",
    "stemble": "https://app.stemble.com",
}

# These are all assignment platforms: the agent may only view status there, never submit/edit work
_RESTRICTED_HOSTS = {urlparse(url).hostname for url in PLATFORMS.values()}

# Best-effort heuristic for scripts that look like they submit/mutate data (not a hard guarantee)
_MUTATION_PATTERN = re.compile(
    r"""method\s*:\s*['"](post|put|patch|delete)['"] | \.submit\s*\( | requestSubmit\s*\(""",
    re.IGNORECASE | re.VERBOSE,
)

mcp = FastMCP("ubc-mcp")

_driver = None
# Browser visibility for this whole server run: hidden (headless) by default,
# flipped by set_browser_visible(). Every (re)launch, including crash recovery
# and restart_browser(), uses this mode.
_headless = default_headless()


def _get_driver():
    global _driver
    if _driver is not None:
        try:
            _ = _driver.title  # cheap call that fails if Chrome/chromedriver died underneath us
            return _driver
        except Exception:
            # covers WebDriverException as well as raw urllib3 connection errors
            # (a dead chromedriver process doesn't always get wrapped by selenium)
            try:
                _driver.quit()
            except Exception:
                pass
            _driver = None
    _driver = get_driver(headless=_headless)
    return _driver


def _current_host(driver) -> str:
    return urlparse(driver.current_url).hostname or ""


def _blocked_on_restricted_platform(driver, action: str) -> str | None:
    host = _current_host(driver)
    if host in _RESTRICTED_HOSTS:
        return (
            f"error: {action} is blocked on {host} — this server only allows viewing "
            "assignment status there, not editing or submitting work"
        )
    return None


@mcp.tool()
def open_url(url: str) -> str:
    """Navigate the shared browser to a URL and return its title and final URL."""
    driver = _get_driver()
    driver.get(url)
    return f"title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def restart_browser() -> str:
    """Force-quit and recreate the shared browser session (use if browser tools start erroring, e.g. 'connection refused' / dead session)."""
    global _driver
    if _driver is not None:
        try:
            _driver.quit()
        except Exception:
            pass
        _driver = None
    driver = _get_driver()
    return f"restarted browser -> title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def set_browser_visible(visible: bool, reason: str = "") -> str:
    """Show or hide the shared browser window. It runs hidden (headless) by default.

    Set visible=True ONLY when the user has to do something in the browser themselves --
    e.g. a CAPTCHA, a 2FA/Duo screen that needs a choice, a login or consent page that
    can't be automated, or the user explicitly asks to see the page. Pass a short
    'reason' and tell the user exactly what to do in the window. Once they're done,
    call set_browser_visible(visible=False) to hide it again; don't leave it visible
    for routine browsing. (CWL Duo prompts are already shown and re-hidden
    automatically by authenticate/open_platform.)

    Switching restarts Chrome: open tabs, the active tab and all cookies/logins are
    kept, but unsaved form input and in-page state are lost. The choice applies to
    every later browser launch until changed.
    """
    global _driver, _headless
    want_headless = not visible
    label = "visible" if visible else "hidden"
    _headless = want_headless

    driver = _driver
    alive = False
    if driver is not None:
        try:
            _ = driver.title
            alive = True
        except Exception:
            alive = False

    if alive and getattr(driver, "_mcp_headless", None) == want_headless:
        if visible:
            bring_to_front(driver)
        return f"browser already {label}; url={driver.current_url!r}"

    if alive:
        _driver = relaunch(driver, headless=want_headless)
    else:
        _driver = get_driver(headless=want_headless)
    suffix = f" (reason: {reason})" if reason else ""
    return f"browser is now {label}{suffix}; title={_driver.title!r} url={_driver.current_url!r}"


@mcp.tool()
def authenticate(url: str) -> str:
    """Navigate to a UBC CWL-protected page and log in automatically if a login form is shown."""
    global _driver
    driver = _get_driver()
    driver = CWL_login(driver, url)
    _driver = driver
    return f"title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def open_platform(name: str) -> str:
    """Open a known platform or saved link by short name (webwork, canvas, brightspace, stemble, or anything added via save_link), authenticating via CWL if needed."""
    global _driver
    key = name.lower().strip()
    url = PLATFORMS.get(key) or _load_links().get(key)
    if not url:
        known = sorted(set(PLATFORMS) | set(_load_links()))
        return f"error: unknown platform/link {name!r}. Known: {', '.join(known)}"
    driver = _get_driver()
    driver = CWL_login(driver, url)
    _driver = driver
    return f"title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def save_link(name: str, url: str) -> str:
    """Save a named shortcut URL (e.g. 'webwork-math100') for later use with open_platform."""
    links = _load_links()
    links[name.lower().strip()] = url
    _save_links(links)
    return f"saved {name!r} -> {url!r}"


@mcp.tool()
def list_tabs() -> str:
    """List open browser tabs with their index, title, and URL (current tab marked with *)."""
    driver = _get_driver()
    current = driver.current_window_handle
    lines = []
    for i, handle in enumerate(driver.window_handles):
        driver.switch_to.window(handle)
        marker = "*" if handle == current else " "
        lines.append(f"{marker}[{i}] title={driver.title!r} url={driver.current_url!r}")
    driver.switch_to.window(current)
    return "\n".join(lines)


@mcp.tool()
def open_tab(url: str = "about:blank") -> str:
    """Open a new browser tab (optionally navigating to a URL) and switch to it."""
    driver = _get_driver()
    driver.switch_to.new_window("tab")
    if url and url != "about:blank":
        driver.get(url)
    return f"opened tab [{len(driver.window_handles) - 1}] title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def switch_tab(index: int) -> str:
    """Switch the active tab to the one at the given index (see list_tabs)."""
    driver = _get_driver()
    handles = driver.window_handles
    if not (0 <= index < len(handles)):
        return f"error: index {index} out of range (0..{len(handles) - 1})"
    driver.switch_to.window(handles[index])
    return f"switched to tab [{index}] title={driver.title!r} url={driver.current_url!r}"


@mcp.tool()
def close_tab(index: int = -1) -> str:
    """Close a tab by index (default -1: the current tab) and switch to the next available one."""
    driver = _get_driver()
    handles = driver.window_handles
    target_index = index if index >= 0 else handles.index(driver.current_window_handle)
    if not (0 <= target_index < len(handles)):
        return f"error: index {target_index} out of range (0..{len(handles) - 1})"
    driver.switch_to.window(handles[target_index])
    driver.close()
    remaining = driver.window_handles
    if remaining:
        driver.switch_to.window(remaining[0])
        return f"closed tab [{target_index}], now on title={driver.title!r} url={driver.current_url!r}"
    return f"closed tab [{target_index}], no tabs remain"


@mcp.tool()
def get_page_content(max_chars: int = 3000) -> str:
    """Return the visible text of the current page in the shared browser, truncated to max_chars."""
    driver = _get_driver()
    text = driver.find_element(By.TAG_NAME, "body").text
    return text[:max_chars]


@mcp.tool()
def get_links(max_links: int = 200) -> str:
    """List anchor links on the current page as 'text -> href' pairs, useful for finding navigation targets."""
    driver = _get_driver()
    lines = []
    for el in driver.find_elements(By.TAG_NAME, "a")[:max_links]:
        href = el.get_attribute("href") or ""
        text = el.text.strip().replace("\n", " ")
        if href:
            lines.append(f"{text!r} -> {href}")
    return "\n".join(lines)


@mcp.tool()
def wait_for(css_selector: str, timeout: int = 10) -> str:
    """Wait until an element matching a CSS selector is present on the page (use after navigation before reading content)."""
    driver = _get_driver()
    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, css_selector))
        )
    except TimeoutException:
        return f"error: {css_selector!r} did not appear within {timeout}s"
    return f"found {css_selector!r}"


@mcp.tool()
def screenshot(filename: str = "") -> str:
    """Save a screenshot of the current page to the screenshots/ folder and return its path."""
    driver = _get_driver()
    shots_dir = os.path.join(PROJECT_ROOT, "screenshots")
    os.makedirs(shots_dir, exist_ok=True)
    name = filename or f"screenshot-{int(__import__('time').time())}.png"
    if not name.lower().endswith(".png"):
        name += ".png"
    target = os.path.join(shots_dir, name)
    driver.save_screenshot(target)
    return target


@mcp.tool()
def download_file(url: str, filename: str = "") -> str:
    """Download a file (e.g. a Canvas syllabus or course document) using the shared browser's
    authenticated session, saving it into the mcp-files/ folder, and return the saved path.

    'url' may be a path (resolved against the current page's origin) or a full URL, e.g. a
    Canvas '.../files/<id>/download' link found via get_links() or fetch_api(). Reuses the
    browser's session cookies, so it works on CWL-protected pages without re-authenticating.
    If 'filename' is omitted, it's derived from the response's Content-Disposition header or
    the URL. After downloading, read the file with read_file (text) or read_pdf (PDF).
    """
    driver = _get_driver()
    resolved_url = urljoin(driver.current_url, url)

    session = requests.Session()
    for cookie in driver.get_cookies():
        session.cookies.set(cookie["name"], cookie["value"], domain=cookie.get("domain"))
    try:
        user_agent = driver.execute_script("return navigator.userAgent;")
    except Exception:
        user_agent = None

    try:
        resp = session.get(
            resolved_url,
            headers={"User-Agent": user_agent} if user_agent else None,
            timeout=30,
            allow_redirects=True,
        )
    except requests.RequestException as e:
        return f"error: {e}"
    if resp.status_code >= 400:
        return f"error: HTTP {resp.status_code} fetching {resolved_url!r}"

    name = filename.strip()
    if not name:
        content_disposition = resp.headers.get("Content-Disposition", "")
        match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", content_disposition)
        if match:
            name = match.group(1)
        else:
            name = os.path.basename(urlparse(resp.url).path) or "download"
    name = _safe_filename(name)

    os.makedirs(MCP_FILES_DIR, exist_ok=True)
    target = os.path.join(MCP_FILES_DIR, name)
    with open(target, "wb") as f:
        f.write(resp.content)
    return f"saved {len(resp.content)} bytes -> {target}"


@mcp.tool()
def execute_script(code: str) -> str:
    """Run synchronous JavaScript in the current page (e.g. to pierce shadow DOM or read structured data)
    and return its JSON-serializable result. This is an elevated-privilege tool: it can read cookies,
    session tokens, and page internals. On assignment platforms, scripts that look like they submit or
    mutate data (POST/PUT/PATCH/DELETE fetches, form.submit()) are blocked as a best-effort heuristic --
    not a hard guarantee. Prefer fetch_api for calling site APIs, since it enforces GET-only there.
    """
    driver = _get_driver()
    host = _current_host(driver)
    if host in _RESTRICTED_HOSTS and _MUTATION_PATTERN.search(code):
        return (
            f"error: execute_script looks like it submits/mutates data on {host} — "
            "this server only allows viewing assignment status, not editing/submitting work"
        )
    try:
        result = driver.execute_script(f"return (function() {{ {code} }})();")
    except Exception as e:
        return f"error: {e}"
    try:
        return json.dumps(result, default=str)[:20000]
    except TypeError:
        return str(result)[:20000]


@mcp.tool()
def fetch_api(url: str, method: str = "GET", body: str = "", fields: str = "", max_chars: int = 20000) -> str:
    """Call an API endpoint using the current page's authenticated session (cookies) and return the response.

    'url' may be a path (resolved against the current page's origin) or a full URL. On assignment
    platforms only GET/HEAD are allowed -- this tool cannot be used to submit or edit work there.

    'fields': optional comma-separated keys to keep from each JSON object (applied to every item of a
    list response). Dotted paths reach into nested objects, e.g.
    "id,name,due_at,points_possible,submission.workflow_state". Use it on Canvas -- full objects are
    mostly noise (secure_params, LTI metadata) and get truncated. 'max_chars' caps the output; a
    truncation note is appended when it is hit.
    """
    driver = _get_driver()
    host = _current_host(driver)
    method = method.upper().strip()
    if host in _RESTRICTED_HOSTS and method not in ("GET", "HEAD"):
        return f"error: {method} is blocked on {host} — only GET/HEAD are allowed on assignment platforms"

    script = """
    var callback = arguments[arguments.length - 1];
    var url = arguments[0], method = arguments[1], body = arguments[2];
    var opts = {method: method, credentials: 'include'};
    if (body) { opts.body = body; opts.headers = {'Content-Type': 'application/json'}; }
    fetch(url, opts)
      .then(function(r) { return r.text().then(function(t) { return {status: r.status, body: t}; }); })
      .then(function(res) { callback(res); })
      .catch(function(err) { callback({error: String(err)}); });
    """
    driver.set_script_timeout(15)
    try:
        result = driver.execute_async_script(script, url, method, body or None)
    except Exception as e:
        return f"error: {e}"
    return _format_api_result(result, fields, max_chars)


def _pick_fields(obj, paths):
    """Keep only the given (possibly dotted) key paths from a dict; recurse into lists."""
    if isinstance(obj, list):
        return [_pick_fields(item, paths) for item in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for path in paths:
        head, _, rest = path.partition(".")
        if head not in obj:
            continue
        if rest:
            sub = _pick_fields(obj[head], [rest])
            if isinstance(sub, dict) and isinstance(out.get(head), dict):
                out[head].update(sub)
            else:
                out[head] = sub
        else:
            out[head] = obj[head]
    return out


def _format_api_result(result, fields: str = "", max_chars: int = 20000) -> str:
    """Parse a JSON body (so it isn't double-escaped), optionally filter fields, and cap the size."""
    if isinstance(result, dict) and isinstance(result.get("body"), str):
        try:
            parsed = json.loads(result["body"])
        except ValueError:
            parsed = None
        if parsed is not None:
            if fields:
                paths = [f.strip() for f in fields.split(",") if f.strip()]
                parsed = _pick_fields(parsed, paths)
            result = {**result, "body": parsed}
    text = json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str)
    max_chars = max(1000, int(max_chars or 20000))
    if len(text) > max_chars:
        return text[:max_chars] + (
            f"\n...[TRUNCATED: {len(text)} chars total, showing {max_chars}. "
            "Use 'fields' to drop unneeded keys or a smaller per_page.]"
        )
    return text


# --- Canvas shortcuts ------------------------------------------------------
# One call returns exactly what an agent needs, instead of 5-10 exploratory
# fetch/open/screenshot calls. Uses CANVAS_TOKEN from .env when set (direct
# HTTPS, no browser); otherwise falls back to the logged-in browser session.
# Both paths are GET-only.
CANVAS_BASE = "https://canvas.ubc.ca"
_TAG_RE = re.compile(r"<[^>]+>")


def _html_to_text(html: str | None, limit: int = 4000) -> str:
    import html as _html

    if not html:
        return ""
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/tr)\s*/?>", "\n", html)
    text = re.sub(r"(?i)<\s*li[^>]*>", "- ", text)
    text = _html.unescape(_TAG_RE.sub("", text))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text if len(text) <= limit else text[:limit] + " ...[truncated]"


def _local_time(iso: str | None) -> str:
    """Canvas UTC timestamp -> this machine's local time (matches Google Calendar)."""
    if not iso:
        return "no due date"
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return iso
    return dt.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")


def _canvas_get(path: str):
    """GET a Canvas API path; returns parsed JSON (follows pagination with a token)."""
    token = os.getenv("CANVAS_TOKEN", "").strip()
    url = path if path.startswith("http") else CANVAS_BASE + path
    if token:
        out, pages = None, 0
        while url and pages < 10:
            r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=20)
            if r.status_code == 401:
                raise RuntimeError("CANVAS_TOKEN rejected (401): regenerate it in Canvas > Settings")
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, list):
                return data
            out = (out or []) + data
            url = r.links.get("next", {}).get("url")
            pages += 1
        return out
    # Browser fallback: must be on the Canvas origin for the session cookies to apply.
    driver = _get_driver()
    if _current_host(driver) != urlparse(CANVAS_BASE).hostname:
        driver.get(CANVAS_BASE)
    script = """
    var cb = arguments[arguments.length - 1];
    fetch(arguments[0], {credentials: 'include', headers: {'Accept': 'application/json'}})
      .then(function(r) { return r.text().then(function(t) { cb({status: r.status, body: t}); }); })
      .catch(function(e) { cb({status: 0, body: String(e)}); });
    """
    driver.set_script_timeout(20)
    res = driver.execute_async_script(script, url)
    if res.get("status") != 200:
        raise RuntimeError(f"Canvas returned {res.get('status')}: {str(res.get('body'))[:200]}")
    return json.loads(res["body"].replace("while(1);", "", 1))


@mcp.tool()
def canvas_find_assignments(course_id: int, search: str = "") -> str:
    """List a Canvas course's assignments compactly (id | name | local due | points | status).
    Optional 'search' filters by name. Prefer this over browsing or raw fetch_api."""
    q = f"/api/v1/courses/{course_id}/assignments?per_page=100&include[]=submission&order_by=due_at"
    if search:
        q += "&search_term=" + requests.utils.quote(search)
    try:
        items = _canvas_get(q) or []
    except Exception as e:
        return f"error: {e}"
    lines = []
    for a in items:
        sub = a.get("submission") or {}
        graded = sub.get("score") is not None
        state = f"graded {sub.get('score')}/{a.get('points_possible')}" if graded else (sub.get("workflow_state") or "?")
        lines.append(f"{a['id']} | {a.get('name', '').strip()} | {_local_time(a.get('due_at'))} | "
                     f"{a.get('points_possible')} pts | {state}")
    return "\n".join(lines) or "no assignments found"


@mcp.tool()
def canvas_assignment(course_id: int, assignment_id: int, include_rubric: bool = True, max_desc_chars: int = 4000) -> str:
    """Everything about ONE Canvas assignment in one call: name, local due date, points, file types,
    description as plain text, rubric criteria, and your submission status/score. Linked
    instruction files are listed by id; read them with download_file + read_pdf only if needed."""
    try:
        a = _canvas_get(f"/api/v1/courses/{course_id}/assignments/{assignment_id}?include[]=submission")
    except Exception as e:
        return f"error: {e}"
    sub = a.get("submission") or {}
    exts = a.get("allowed_extensions") or []
    out = [
        f"# {a.get('name', '').strip()}  (course {course_id}, id {assignment_id})",
        f"Due: {_local_time(a.get('due_at'))} | Points: {a.get('points_possible')} | "
        f"Types: {', '.join(a.get('submission_types') or [])}" + (f" ({', '.join(exts)})" if exts else ""),
        f"Your submission: {sub.get('workflow_state', 'none')}"
        + (f", score {sub.get('score')}" if sub.get("score") is not None else "")
        + (", late" if sub.get("late") else "") + (", missing" if sub.get("missing") else ""),
        "",
        "## Description",
        _html_to_text(a.get("description"), max_desc_chars) or "(none)",
    ]
    files = dict(re.findall(r"/files/(\d+)[^\"']*[\"'][^>]*>([^<]{1,120})<", a.get("description") or ""))
    if files:
        out += ["", "## Linked files"] + [f"- {name.strip()} (file id {fid})" for fid, name in files.items()]
    if include_rubric and a.get("rubric"):
        total = (a.get("rubric_settings") or {}).get("points_possible", "?")
        out += ["", f"## Rubric ({total} pts)"]
        for c in a["rubric"]:
            ratings = " / ".join(f"{r.get('description')} {r.get('points') or 0:g}" for r in c.get("ratings", []))
            out.append(f"- [{c.get('points') or 0:g}] {c.get('description', '').strip()}  ({ratings})")
    return "\n".join(out)


@mcp.tool()
def canvas_whats_due(days: int = 7, include_submitted: bool = False) -> str:
    """Everything due across ALL Canvas courses in the next 'days' days (local times), via the planner.
    Achieve/LTI items can show unsubmitted even when done in the external tool."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    q = (f"/api/v1/planner/items?per_page=100&start_date={now.strftime(fmt)}"
         f"&end_date={(now + timedelta(days=days)).strftime(fmt)}")
    try:
        items = _canvas_get(q) or []
    except Exception as e:
        return f"error: {e}"
    lines = []
    for i in items:
        p = i.get("plannable") or {}
        subs = i.get("submissions")
        done = bool(subs.get("submitted")) if isinstance(subs, dict) else False
        if done and not include_submitted:
            continue
        course = re.sub(r"\s+20\d\dW\d.*$", "", i.get("context_name") or "")
        when = p.get("due_at") or p.get("todo_date") or i.get("plannable_date")
        lines.append(f"{_local_time(when)} | {course} | {p.get('title', '').strip()} | "
                     f"{i.get('plannable_type')}" + (" | submitted" if done else ""))
    return "\n".join(lines) or f"nothing due in the next {days} days"


@mcp.tool()
def click_element(css_selector: str) -> str:
    """Click the first element matching a CSS selector on the current page.

    On assignment platforms, only navigation is allowed (an <a> element with an href, e.g. a
    quicklink or LTI launch) -- clicking anything else (buttons, submit inputs, etc.) is blocked.
    """
    driver = _get_driver()
    host = _current_host(driver)
    try:
        element = driver.find_element(By.CSS_SELECTOR, css_selector)
    except NoSuchElementException as e:
        return f"error: {e}"
    if host in _RESTRICTED_HOSTS:
        is_link = element.tag_name.lower() == "a" and element.get_attribute("href")
        if not is_link:
            return (
                f"error: click_element is blocked on {host} for non-navigation elements — "
                "this server only allows following links there, not submitting/editing work"
            )
    try:
        element.click()
    except TimeoutException as e:
        return f"error: {e}"
    return f"clicked {css_selector!r}, now at {driver.current_url!r}"


@mcp.tool()
def type_text(css_selector: str, text: str, submit: bool = False) -> str:
    """Type text into the first element matching a CSS selector, optionally pressing Enter. Blocked on assignment platforms."""
    from selenium.webdriver.common.keys import Keys

    driver = _get_driver()
    blocked = _blocked_on_restricted_platform(driver, "type_text")
    if blocked:
        return blocked
    try:
        field = driver.find_element(By.CSS_SELECTOR, css_selector)
    except NoSuchElementException as e:
        return f"error: {e}"
    field.send_keys(text)
    if submit:
        field.send_keys(Keys.RETURN)
    return f"typed into {css_selector!r}"


@mcp.tool()
def list_dir(path: str = ".") -> str:
    """List files and folders at the given path (relative paths are resolved from the project root)."""
    target = _resolve_path(path)
    entries = os.listdir(target)
    return "\n".join(sorted(entries))


@mcp.tool()
def read_file(path: str, max_chars: int = 20000) -> str:
    """Read a text file's contents (relative paths are resolved from the project root)."""
    target = _resolve_path(path)
    with open(target, "r", encoding="utf-8", errors="replace") as f:
        return f.read(max_chars)


@mcp.tool()
def read_pdf(path: str, max_chars: int = 20000) -> str:
    """Extract and return text from a PDF file, e.g. a syllabus saved via download_file() into
    mcp-files/ (relative paths are resolved from the project root). Truncated to max_chars."""
    target = _resolve_path(path)
    try:
        from pypdf import PdfReader
    except ImportError:
        return "error: pypdf is not installed. Run: pip install pypdf"
    try:
        reader = PdfReader(target)
    except Exception as e:
        return f"error: {e}"
    chunks = []
    total = 0
    for page in reader.pages:
        if total >= max_chars:
            break
        text = page.extract_text() or ""
        chunks.append(text)
        total += len(text)
    return "\n".join(chunks)[:max_chars]


@mcp.tool()
def run_python(code: str, timeout: int = 30) -> str:
    """Execute a Python snippet in a subprocess and return stdout/stderr. Disabled unless MCP_ALLOW_EXEC=1."""
    if not EXEC_ENABLED:
        return "error: run_python is disabled (set MCP_ALLOW_EXEC=1 in the environment to enable)"
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


@mcp.tool()
def run_shell(command: str, timeout: int = 30) -> str:
    """Execute a shell command and return stdout/stderr. Disabled unless MCP_ALLOW_EXEC=1."""
    if not EXEC_ENABLED:
        return "error: run_shell is disabled (set MCP_ALLOW_EXEC=1 in the environment to enable)"
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


if __name__ == "__main__":
    mcp.run()
