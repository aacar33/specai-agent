"""One page driver for every contract URL.

The model does not write Playwright. It may only name a control this driver has
already seen. An anchor with a role or an accessible name is a control even when
it has no address. A control drawn off the page is omitted. A covered input is
clicked through its label.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .assertions import compare as compare_values

_OBSERVE = r"""
() => {
  const typeRoles = {
    text: "textbox", email: "textbox", search: "textbox", password: "textbox",
    tel: "textbox", url: "textbox", number: "textbox", "": "textbox",
    submit: "button", button: "button", reset: "button",
    checkbox: "checkbox", radio: "radio",
  };
  const explicitRoles = {
    button: "button", link: "link", textbox: "textbox",
    checkbox: "checkbox", radio: "radio", combobox: "combobox",
  };
  const onScreen = (el) => {
    if (String(el.className || "").includes("hidden-accessible")) return true;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return false;
    if (rect.right <= 0 || rect.left >= window.innerWidth) return false;
    return true;
  };
  const controls = [];
  const seen = new Set();
  let n = 0;
  for (const el of document.querySelectorAll("input, textarea, button, select, a")) {
    if (!onScreen(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const label = el.labels && el.labels.length
      ? (el.labels[0].textContent || "").replace(/\s+/g, " ").trim()
      : "";
    const visible = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    const submitValue = tag === "input" && ["submit", "button", "reset"].includes(type)
      ? String(el.value || "").trim() : "";
    const name = (label || el.getAttribute("aria-label") || el.getAttribute("placeholder")
      || visible || submitValue || "").replace(/\s+/g, " ").trim().slice(0, 80);
    const explicit = explicitRoles[(el.getAttribute("role") || "").toLowerCase()] || null;
    let role = null;
    if (tag === "textarea") role = "textbox";
    else if (tag === "select") role = "combobox";
    else if (tag === "button") role = explicit || "button";
    else if (tag === "input") role = explicit || typeRoles[type] || null;
    else if (tag === "a") role = explicit || (el.hasAttribute("href") || name ? "link" : null);
    if (!role) continue;
    const elementId = el.id || "";
    let key = elementId || `n${n}`;
    while (seen.has(key)) key = `${key}-${n}`;
    seen.add(key);
    n += 1;
    el.setAttribute("data-specai-id", key);
    const hidden = String(el.className || "").includes("hidden-accessible");
    controls.push({
      id: key,
      role,
      name,
      element_id: elementId,
      checked: "checked" in el ? el.checked : null,
      value: "value" in el && tag !== "BUTTON" ? String(el.value ?? "") : "",
      hidden,
      text: (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120),
    });
  }
  const texts = [];
  const addText = (value) => {
    const text = String(value || "").replace(/\s+/g, " ").trim().slice(0, 200);
    if (text && !texts.includes(text) && texts.length < 80) texts.push(text);
  };
  for (const el of document.querySelectorAll("h1, h2, h3, h4, h5, h6, [role=heading]")) {
    if (!onScreen(el)) continue;
    const name = (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80);
    if (!name) continue;
    let key = el.id || `heading-${n}`;
    while (seen.has(key)) key = `${key}-${n}`;
    seen.add(key);
    n += 1;
    el.setAttribute("data-specai-id", key);
    controls.push({
      id: key,
      role: "heading",
      name,
      element_id: el.id || "",
      checked: null,
      value: "",
      hidden: false,
      text: name,
    });
    addText(name);
  }
  for (const line of (document.body ? document.body.innerText : "").split(/\n+/)) addText(line);
  let rows = 0;
  for (const tr of document.querySelectorAll("table tbody tr")) {
    if (rows >= 40) break;
    const style = window.getComputedStyle(tr);
    if (style.display === "none" || style.visibility === "hidden") continue;
    const cells = [...tr.querySelectorAll("td, th")]
      .map((cell) => (cell.innerText || "").replace(/\s+/g, " ").trim())
      .filter(Boolean);
    if (!cells.length) continue;
    const name = cells[0].slice(0, 80);
    const text = cells.join(" ").slice(0, 200);
    let key = `row-${rows}`;
    while (seen.has(key)) key = `${key}-${rows}`;
    seen.add(key);
    tr.setAttribute("data-specai-id", key);
    controls.push({
      id: key,
      role: "row",
      name,
      element_id: tr.id || "",
      checked: null,
      value: "",
      hidden: false,
      text,
    });
    if (!texts.includes(text) && texts.length < 80) texts.push(text);
    for (const cell of cells) {
      const shown = cell.slice(0, 200);
      if (shown && !texts.includes(shown) && texts.length < 80) texts.push(shown);
    }
    rows += 1;
  }
  return {controls, texts};
}
"""

_FINGERPRINT = r"""
() => JSON.stringify([...document.querySelectorAll("input, button, h1, p, tbody")].map((el) => [
  el.id, el.checked ?? null, "value" in el ? el.value : "", (el.innerText || "").slice(0, 40),
]))
"""


class DriverError(RuntimeError):
    """A requested action does not match the latest observation."""


@dataclass(frozen=True)
class Control:
    id: str
    role: str | None
    name: str
    element_id: str
    checked: bool | None
    value: str
    hidden: bool
    text: str


@dataclass
class Snapshot:
    url: str
    title: str
    texts: list[str]
    controls: list[Control]

    def find(self, role: str, name: str) -> Control:
        wanted = " ".join(name.split()).casefold()
        matches = [
            item for item in self.controls if item.role == role and " ".join(item.name.split()).casefold() == wanted
        ]
        if len(matches) != 1:
            found = [f"{item.role}:{item.name}" for item in self.controls if item.role == role]
            raise DriverError(f"Expected one {role} named {name!r}, found {len(matches)} ({found})")
        return matches[0]

    def to_json(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "texts": self.texts,
            "controls": [asdict(item) for item in self.controls],
        }


def controls_from_rows(rows: list[dict]) -> list[Control]:
    controls = []
    for row in rows:
        controls.append(
            Control(
                id=str(row.get("id") or ""),
                role=row.get("role"),
                name=str(row.get("name") or ""),
                element_id=str(row.get("element_id") or ""),
                checked=row.get("checked") if isinstance(row.get("checked"), bool) else None,
                value=str(row.get("value") or ""),
                hidden=bool(row.get("hidden")),
                text=str(row.get("text") or ""),
            )
        )
    return controls


def click_uses_label(control: Control) -> bool:
    """A hidden-accessible input is operated through its label."""
    return bool(control.hidden and control.element_id)


class Session:
    """A live page. Every action refreshes the snapshot the next action may use."""

    def __init__(self, playwright, browser, page):
        self._playwright = playwright
        self._browser = browser
        self.page = page
        self.snapshot = Snapshot(url=page.url, title="", texts=[], controls=[])

    def refresh(self) -> Snapshot:
        raw = self.page.evaluate(_OBSERVE)
        self.snapshot = Snapshot(
            url=self.page.url,
            title=self.page.title(),
            texts=list(raw.get("texts") or []),
            controls=controls_from_rows(raw.get("controls") or []),
        )
        return self.snapshot

    def close(self) -> None:
        self._browser.close()
        self._playwright.stop()

    def _require(self, control_id: str) -> Control:
        for item in self.snapshot.controls:
            if item.id == control_id:
                return item
        raise DriverError(f"Control {control_id!r} is not in the current snapshot")

    def _locator(self, control: Control):
        return self.page.locator(f'[data-specai-id="{control.id}"]')

    def _click_label(self, control: Control) -> None:
        label = self.page.locator(f'label[for="{control.element_id}"]')
        if label.count() == 0:
            raise DriverError(f"Control {control.id} has no label to click")
        label.first.click(timeout=5000)

    def _perform_click(self, control: Control) -> None:
        if click_uses_label(control):
            self._click_label(control)
            return
        try:
            self._locator(control).click(timeout=5000)
        except Exception as error:
            if "intercepts pointer events" in str(error) and control.element_id:
                self._click_label(control)
                return
            raise

    def _disabled(self, control_id: str):
        return self.page.evaluate(
            """(id) => {
              const el = document.querySelector(`[data-specai-id="${id}"]`);
              if (!el) return null;
              return !!el.disabled;
            }""",
            control_id,
        )

    def _settle(self, before: str, control_id: str) -> None:
        """Wait out a disabled control, otherwise until the page changes and holds still."""
        deadline = time.monotonic() + 8
        saw_disabled = False
        last = before
        quiet = 0
        while time.monotonic() < deadline:
            disabled = self._disabled(control_id)
            if disabled:
                saw_disabled = True
                quiet = 0
            elif saw_disabled:
                return
            current = self.page.evaluate(_FINGERPRINT)
            if current != last:
                last = current
                quiet = 0
            else:
                quiet += 1
                if not saw_disabled and current != before and quiet >= 2:
                    return
            self.page.wait_for_timeout(200)

    def click(self, control_id: str) -> Snapshot:
        control = self._require(control_id)
        before = self.page.evaluate(_FINGERPRINT)
        self._perform_click(control)
        self._settle(before, control.id)
        return self.refresh()

    def fill(self, control_id: str, value: str) -> Snapshot:
        control = self._require(control_id)
        self._locator(control).fill(value, timeout=5000)
        return self.refresh()

    def press(self, control_id: str, key: str) -> Snapshot:
        control = self._require(control_id)
        self._locator(control).press(key, timeout=5000)
        return self.refresh()


ROLES = ("textbox", "button", "checkbox", "radio", "link", "combobox")
READS = ("value", "checked", "present", "texts")
PRESS_KEYS = (
    "Space",
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowLeft",
    "ArrowRight",
    "ArrowUp",
    "ArrowDown",
    "Home",
    "End",
)
_PAGE_URL = re.compile(r"(?m)^URL:[ \t]*(https?://\S+)")


def contract_page_url(text: str) -> str | None:
    """The contract's page URL, when the product context names one."""
    match = _PAGE_URL.search(text or "")
    if not match:
        return None
    return match.group(1).rstrip(").,")


def control_lines(snapshot: dict) -> str:
    lines = []
    for item in snapshot.get("controls") or []:
        if not item.get("role"):
            continue
        bits = [f"{item['role']} {item.get('name', '')!r} id={item.get('id', '')}"]
        if item.get("value"):
            bits.append(f"value={item['value']!r}")
        if item.get("checked") is not None:
            bits.append(f"checked={item['checked']}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def describe_snapshot(snapshot: dict) -> str:
    controls = control_lines(snapshot).splitlines() or ["(none)"]
    texts = snapshot.get("texts") or ["(none)"]
    return "Controls:\n" + "\n".join(controls) + "\nTexts:\n" + "\n".join(texts)


def label_stem(name: str) -> str:
    """The part of a name that stays put when a count is added, such as Cart in 'Cart, 2 items'."""
    text = " ".join(str(name or "").split()).casefold()
    if "," not in text:
        return ""
    return text.split(",", 1)[0].strip()


def _folded(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def _same_label(left: str, right: str) -> bool:
    if _folded(left) == _folded(right):
        return True
    stem = label_stem(left)
    return bool(stem) and stem == label_stem(right)


def resolve_control(snapshot: Snapshot, step: dict) -> Control:
    """The control this step names.

    An id is used while it still has that role and the same label. A label that has
    grown a count, such as Cart, empty becoming Cart, 2 items, is still that control.
    A name that belongs to one control is used even when the id points somewhere else.
    """
    control_id = str(step.get("id") or "").strip()
    role = str(step.get("role") or "")
    raw = str(step.get("name") or "")
    if control_id:
        for item in snapshot.controls:
            if item.id != control_id:
                continue
            if (not role or item.role == role) and _same_label(item.name, raw):
                return item
            break
    if role:
        try:
            return snapshot.find(role, raw)
        except DriverError:
            pass
    exact = [item for item in snapshot.controls if raw.strip() and _folded(item.name) == _folded(raw)]
    if len(exact) == 1:
        return exact[0]
    stem = label_stem(raw)
    if stem:
        evolved = [
            item for item in snapshot.controls if label_stem(item.name) == stem and (not role or item.role == role)
        ]
        if len(evolved) != 1 and role:
            evolved = [item for item in snapshot.controls if label_stem(item.name) == stem]
        if len(evolved) == 1:
            return evolved[0]
    if not role:
        raise DriverError("Step names no control in the current snapshot")
    return snapshot.find(role, raw)


def _matching(snapshot: Snapshot, step: dict) -> list[Control]:
    role = str(step.get("role") or "")
    name = str(step.get("name") or "")
    wanted = " ".join(name.split()).casefold() if name else None
    found = []
    for item in snapshot.controls:
        if role and item.role != role:
            continue
        if wanted is not None and " ".join(item.name.split()).casefold() != wanted:
            continue
        found.append(item)
    return found


def _read(snapshot: Snapshot, step: dict):
    kind = step.get("read")
    if kind == "texts":
        return "\n".join(snapshot.texts)
    if kind == "present":
        control_id = str(step.get("id") or "").strip()
        if control_id:
            # Ids are reused across page updates. An id alone is not enough: the role (and name,
            # when given) must still describe that control, or a later button can look like a
            # removed checkbox.
            role = str(step.get("role") or "")
            wanted = " ".join(str(step.get("name") or "").split()).casefold()
            for item in snapshot.controls:
                if item.id != control_id:
                    continue
                if role and item.role != role:
                    return 0
                if wanted and " ".join(item.name.split()).casefold() != wanted:
                    return 0
                return 1
            return 0
        count = len(_matching(snapshot, step))
        if count == 0 and str(step.get("role") or "") == "heading" and str(step.get("name") or "").strip():
            wanted = " ".join(str(step.get("name") or "").split()).casefold()
            count = sum(1 for line in snapshot.texts if " ".join(line.split()).casefold() == wanted)
        return count
    control = resolve_control(snapshot, step)
    if kind == "value":
        return control.value
    if kind == "checked":
        return control.checked
    raise DriverError(f"Unknown read {kind!r}")


def snapshot_brief(snapshot: Snapshot) -> dict:
    return {
        "url": snapshot.url,
        "texts": list(snapshot.texts),
        "controls": [
            {"id": item.id, "role": item.role, "name": item.name, "checked": item.checked, "value": item.value}
            for item in snapshot.controls
            if item.role
        ],
    }


def run_steps(session: Session, steps: list[dict]) -> dict:
    """Run actions against the live snapshot. An unknown control is rejected before the action."""
    observations = []
    assertions = []
    number = 0
    for index, step in enumerate(steps, 1):
        op = step.get("op")
        if op in {"click", "fill", "press"}:
            try:
                control = resolve_control(session.snapshot, step)
            except DriverError as error:
                return {
                    "status": "ERROR",
                    "error": f"Step {index}: {error}",
                    "steps": observations,
                    "assertions": assertions,
                }
            try:
                if op == "click":
                    session.click(control.id)
                elif op == "fill":
                    session.fill(control.id, str(step.get("value") or ""))
                    key = str(step.get("key") or "").strip()
                    if key in PRESS_KEYS or len(key) == 1:
                        session.press(control.id, key)
                else:
                    session.press(control.id, str(step.get("key") or ""))
            except DriverError as error:
                return {
                    "status": "ERROR",
                    "error": f"Step {index}: {error}",
                    "steps": observations,
                    "assertions": assertions,
                }
            except Exception as error:
                return {
                    "status": "ERROR",
                    "error": f"Step {index}: {error}",
                    "steps": observations,
                    "assertions": assertions,
                }
            observations.append(
                {
                    "step": index,
                    "tool": op,
                    "args": {"id": control.id, "role": control.role, "name": control.name},
                    "result": snapshot_brief(session.snapshot),
                }
            )
            continue
        if op != "check":
            return {
                "status": "ERROR",
                "error": f"Step {index}: unknown action {op!r}",
                "steps": observations,
                "assertions": assertions,
            }
        number += 1
        try:
            actual = _read(session.snapshot, step)
            passed = compare_values(actual, step.get("compare"), step.get("expected"))
            error = None
        except DriverError as error:
            actual, passed, error = None, False, str(error)
        assertions.append(
            {
                "number": number,
                "step": index,
                "field": step.get("read"),
                "compare": step.get("compare"),
                "expected": step.get("expected"),
                "clause": step.get("clause"),
                "quote": step.get("quote"),
                "basis": step.get("basis"),
                "passed": passed,
                "actual": actual,
                "error": error,
            }
        )
        observations.append(
            {
                "step": index,
                "tool": "check",
                "args": {"read": step.get("read"), "role": step.get("role"), "name": step.get("name")},
                "result": {"actual": actual, "texts": list(session.snapshot.texts)},
            }
        )
    if not assertions:
        return {"status": "ERROR", "error": "The script has no checks", "steps": observations, "assertions": []}
    status = "PASS" if all(item["passed"] for item in assertions) else "FAIL"
    return {"status": status, "error": None, "steps": observations, "assertions": assertions}


def advance_page(url: str, steps: list[dict]) -> dict:
    """Run the steps so far and return the page they leave behind.

    An action that opens a new page is followed by this snapshot. Later steps
    name controls from it, not from the page that came before.
    """
    session = open_page(url)
    try:
        for index, step in enumerate(steps or [], 1):
            op = step.get("op")
            if op == "check":
                continue
            if op not in {"click", "fill", "press"}:
                return {
                    "status": "ERROR",
                    "error": f"Step {index}: unknown action {op!r}",
                    "snapshot": session.snapshot.to_json(),
                }
            try:
                control = resolve_control(session.snapshot, step)
                if op == "click":
                    session.click(control.id)
                elif op == "fill":
                    session.fill(control.id, str(step.get("value") or ""))
                    key = str(step.get("key") or "").strip()
                    if key in PRESS_KEYS or len(key) == 1:
                        session.press(control.id, key)
                else:
                    session.press(control.id, str(step.get("key") or ""))
            except DriverError as error:
                return {"status": "ERROR", "error": f"Step {index}: {error}", "snapshot": session.snapshot.to_json()}
            except Exception as error:
                return {"status": "ERROR", "error": f"Step {index}: {error}", "snapshot": session.snapshot.to_json()}
        return {"status": "PASS", "error": None, "snapshot": session.snapshot.to_json()}
    finally:
        session.close()


def execute_page(url: str, steps: list[dict]) -> dict:
    session = open_page(url)
    try:
        return run_steps(session, steps)
    finally:
        session.close()


def open_page(url: str) -> Session:
    from playwright.sync_api import sync_playwright

    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto(url, wait_until="load", timeout=60000)
    session = Session(playwright, browser, page)
    session.refresh()
    return session


def _check(name: str, ok: bool, detail: str, checks: list[dict]) -> None:
    checks.append({"name": name, "ok": ok, "detail": detail})


def exercise_selenium(session: Session) -> list[dict]:
    checks: list[dict] = []
    text = session.snapshot.find("textbox", "Text input")
    session.fill(text.id, "Codex sample")
    current = session.snapshot.find("textbox", "Text input")
    _check("text field", current.value == "Codex sample", current.value, checks)
    readonly = session.snapshot.find("textbox", "Readonly input")
    session.press(readonly.id, "Space")
    readonly = session.snapshot.find("textbox", "Readonly input")
    _check("readonly stays", readonly.value == "Readonly input", readonly.value, checks)
    session.click(session.snapshot.find("button", "Submit").id)
    joined = "\n".join(session.snapshot.texts)
    _check("submitted heading", "Form submitted" in joined, joined, checks)
    _check("received", "Received!" in joined, joined, checks)
    return checks


def exercise_dynamic(session: Session) -> list[dict]:
    checks: list[dict] = []
    session.click(session.snapshot.find("button", "Remove").id)
    present = [item for item in session.snapshot.controls if item.role == "checkbox"]
    _check("checkbox removed", not present, str([item.name for item in present]), checks)
    session.click(session.snapshot.find("button", "Add").id)
    boxes = [item for item in session.snapshot.controls if item.role == "checkbox"]
    _check("checkbox restored", len(boxes) == 1, str([item.name for item in boxes]), checks)
    _check(
        "restored unchecked",
        bool(boxes) and boxes[0].checked is False,
        str(boxes[0].checked if boxes else None),
        checks,
    )
    return checks


def exercise_checkboxradio(session: Session) -> list[dict]:
    checks: list[dict] = []
    session.click(session.snapshot.find("radio", "New York").id)
    ny = session.snapshot.find("radio", "New York")
    _check("new york selected", ny.checked is True, str(ny.checked), checks)
    session.click(session.snapshot.find("radio", "Paris").id)
    ny = session.snapshot.find("radio", "New York")
    paris = session.snapshot.find("radio", "Paris")
    _check("paris selected", paris.checked is True, str(paris.checked), checks)
    _check("new york cleared", ny.checked is False, str(ny.checked), checks)
    return checks


EXERCISES = {
    "https://www.selenium.dev/selenium/web/web-form.html": exercise_selenium,
    "https://the-internet.herokuapp.com/dynamic_controls": exercise_dynamic,
    "https://jqueryui.com/resources/demos/checkboxradio/default.html": exercise_checkboxradio,
}


def exercise(url: str) -> dict:
    session = open_page(url)
    try:
        runner = EXERCISES.get(url)
        if runner is None:
            return {"url": url, "snapshot": session.snapshot.to_json(), "checks": []}
        checks = runner(session)
        return {"url": url, "ok": all(item["ok"] for item in checks), "checks": checks}
    finally:
        session.close()


def main(argv: list[str] | None = None) -> int:
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--snapshot"] and len(args) == 3:
        session = open_page(args[1])
        try:
            Path(args[2]).write_text(json.dumps(session.snapshot.to_json()), encoding="utf-8")
        finally:
            session.close()
        return 0
    if args[:1] == ["--advance"] and len(args) == 3:
        payload = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        result = advance_page(payload["url"], payload.get("steps") or [])
        Path(args[2]).write_text(json.dumps(result), encoding="utf-8")
        return 0 if result.get("status") == "PASS" else 1
    if args[:1] == ["--run"] and len(args) == 3:
        payload = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        result = execute_page(payload["url"], payload["steps"])
        Path(args[2]).write_text(json.dumps(result), encoding="utf-8")
        return 0 if result.get("status") == "PASS" else 1
    urls = args or list(EXERCISES)
    reports = [exercise(url) for url in urls]
    print(json.dumps(reports, indent=2, ensure_ascii=False))
    return 0 if all(item.get("ok", True) for item in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
