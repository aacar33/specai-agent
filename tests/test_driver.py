from specai.assertions import compare
from specai.driver import (
    Control,
    Snapshot,
    _read,
    click_uses_label,
    contract_page_url,
    controls_from_rows,
    run_steps,
)


def test_hidden_input_is_clicked_through_its_label():
    rows = [
        {
            "id": "radio-1",
            "role": "radio",
            "name": "New York",
            "element_id": "radio-1",
            "checked": False,
            "value": "on",
            "hidden": True,
            "text": "",
        }
    ]
    control = controls_from_rows(rows)[0]
    assert click_uses_label(control)
    visible = Control("submit", "button", "Submit", "submit", None, "", False, "Submit")
    assert not click_uses_label(visible)


def test_find_requires_one_matching_control():
    snapshot = Snapshot(
        "http://example",
        "Demo",
        [],
        controls_from_rows(
            [
                {
                    "id": "radio-1",
                    "role": "radio",
                    "name": "New York",
                    "element_id": "radio-1",
                    "checked": False,
                    "hidden": True,
                },
                {
                    "id": "radio-2",
                    "role": "radio",
                    "name": "Paris",
                    "element_id": "radio-2",
                    "checked": False,
                    "hidden": True,
                },
            ]
        ),
    )
    assert snapshot.find("radio", "Paris").id == "radio-2"


def test_a_page_url_is_a_contract_line():
    assert contract_page_url("URL: https://example.test/form.\n") == "https://example.test/form"
    assert contract_page_url("See https://example.test/docs in the manual") is None
    assert contract_page_url("The product is a local database.") is None


class _Page:
    def __init__(self, controls, texts=None):
        self.snapshot = Snapshot("http://example", "Demo", list(texts or []), controls)
        self.clicked = []
        self.filled = []
        self.pressed = []

    def click(self, control_id):
        self.clicked.append(control_id)
        self.snapshot = Snapshot(
            self.snapshot.url,
            self.snapshot.title,
            self.snapshot.texts,
            [item for item in self.snapshot.controls if item.id != "checkbox"],
        )
        return self.snapshot

    def fill(self, control_id, value):
        self.filled.append((control_id, value))
        controls = []
        for item in self.snapshot.controls:
            if item.id == control_id:
                controls.append(
                    Control(item.id, item.role, item.name, item.element_id, item.checked, value, item.hidden, item.text)
                )
            else:
                controls.append(item)
        self.snapshot = Snapshot(self.snapshot.url, self.snapshot.title, ["Form submitted", "Received!"], controls)
        return self.snapshot

    def press(self, control_id, key):
        self.pressed.append((control_id, key))
        return self.snapshot


def test_fill_with_a_key_presses_that_key():
    page = _Page(
        controls_from_rows(
            [
                {"id": "n1", "role": "textbox", "name": "What needs to be done?", "element_id": ""},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {
                "op": "fill",
                "id": "n1",
                "role": "textbox",
                "name": "What needs to be done?",
                "value": "Buy milk",
                "key": "Enter",
            },
            {
                "op": "check",
                "read": "texts",
                "role": "",
                "name": "",
                "compare": "contains",
                "expected": "Form submitted",
                "clause": "C1",
                "quote": "shows",
                "basis": "literal",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert page.filled == [("n1", "Buy milk")]
    assert page.pressed == [("n1", "Enter")]


def test_fill_ignores_placeholder_key_values():
    page = _Page(
        controls_from_rows(
            [
                {"id": "n1", "role": "textbox", "name": "Text input", "element_id": ""},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {
                "op": "fill",
                "id": "n1",
                "role": "textbox",
                "name": "Text input",
                "value": "Codex sample",
                "key": "value",
            },
            {
                "op": "check",
                "read": "texts",
                "role": "",
                "name": "",
                "compare": "contains",
                "expected": "Form submitted",
                "clause": "C1",
                "quote": "shows",
                "basis": "literal",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert page.filled == [("n1", "Codex sample")]
    assert page.pressed == []



def test_a_recycled_id_does_not_override_the_named_control():
    page = _Page(
        controls_from_rows(
            [
                {"id": "n3", "role": "button", "name": "Add", "element_id": ""},
                {"id": "n6", "role": "link", "name": "Elemental Selenium", "element_id": ""},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {"op": "click", "id": "n6", "role": "button", "name": "Add"},
            {
                "op": "check",
                "read": "present",
                "role": "button",
                "name": "Add",
                "compare": "equals",
                "expected": 1,
                "clause": "C1",
                "quote": "restores",
                "basis": "inferred",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert page.clicked == ["n3"]


def test_unknown_control_is_rejected_before_the_click():
    page = _Page(
        controls_from_rows(
            [
                {"id": "submit", "role": "button", "name": "Submit", "element_id": "submit"},
            ]
        )
    )
    result = run_steps(page, [{"op": "click", "role": "button", "name": "Missing", "id": ""}])
    assert result["status"] == "ERROR"
    assert page.clicked == []
    assert "Missing" in result["error"]


def test_a_count_in_the_name_still_clicks_that_control():
    page = _Page(
        controls_from_rows(
            [
                {"id": "n1", "role": "button", "name": "Cart, 2 items"},
                {"id": "add", "role": "button", "name": "Add to cart"},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {"op": "click", "id": "n1", "role": "button", "name": "Cart, empty"},
            {
                "op": "check",
                "read": "present",
                "role": "button",
                "name": "Cart, 2 items",
                "id": "n1",
                "compare": "equals",
                "expected": 1,
                "clause": "C1",
                "quote": "cart",
                "basis": "inferred",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert page.clicked == ["n1"]


def test_a_borrowed_id_does_not_replace_the_named_control():
    page = _Page(
        controls_from_rows(
            [
                {"id": "n21", "role": "link", "name": "X"},
                {"id": "back-to-products", "role": "button", "name": "Back to products"},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {"op": "click", "id": "n21", "role": "link", "name": "Back to products"},
            {
                "op": "check",
                "read": "present",
                "role": "button",
                "name": "Back to products",
                "id": "back-to-products",
                "compare": "equals",
                "expected": 1,
                "clause": "C1",
                "quote": "back",
                "basis": "inferred",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert page.clicked == ["back-to-products"]


def test_an_id_counts_that_control_when_the_name_is_shared():
    page = _Page(
        controls_from_rows(
            [
                {"id": "item_4_img_link", "role": "link", "name": "View details for Sauce Labs Backpack"},
                {"id": "item_4_title_link", "role": "link", "name": "View details for Sauce Labs Backpack"},
            ]
        )
    )
    one = run_steps(
        page,
        [
            {
                "op": "check",
                "read": "present",
                "role": "link",
                "name": "View details for Sauce Labs Backpack",
                "id": "item_4_title_link",
                "compare": "equals",
                "expected": 1,
                "clause": "C1",
                "quote": "catalogue",
                "basis": "inferred",
            }
        ],
    )
    both = run_steps(
        page,
        [
            {
                "op": "check",
                "read": "present",
                "role": "link",
                "name": "View details for Sauce Labs Backpack",
                "id": "",
                "compare": "equals",
                "expected": 2,
                "clause": "C1",
                "quote": "catalogue",
                "basis": "inferred",
            }
        ],
    )
    gone = run_steps(
        page,
        [
            {
                "op": "check",
                "read": "present",
                "role": "link",
                "name": "View details for Sauce Labs Backpack",
                "id": "removed",
                "compare": "equals",
                "expected": 0,
                "clause": "C1",
                "quote": "catalogue",
                "basis": "inferred",
            }
        ],
    )
    assert one["status"] == "PASS"
    assert both["assertions"][0]["actual"] == 2
    assert gone["assertions"][0]["actual"] == 0


def test_a_visible_page_title_satisfies_a_heading_check():
    page = _Page([], texts=["Products", "Sauce Labs Backpack", "Sauce Labs Bike Light"])
    result = run_steps(
        page,
        [
            {
                "op": "check",
                "read": "present",
                "role": "heading",
                "name": "Products",
                "compare": "equals",
                "expected": 1,
                "clause": "C1",
                "quote": "Products",
                "basis": "inferred",
            },
            {
                "op": "check",
                "read": "texts",
                "role": "",
                "name": "",
                "compare": "contains",
                "expected": "Sauce Labs Backpack",
                "clause": "C2",
                "quote": "Sauce Labs Backpack",
                "basis": "literal",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert [item["actual"] for item in result["assertions"]] == [
        1,
        "Products\nSauce Labs Backpack\nSauce Labs Bike Light",
    ]


def test_actions_read_the_snapshot_they_leave_behind():
    page = _Page(
        controls_from_rows(
            [
                {"id": "text", "role": "textbox", "name": "Text input", "element_id": "text", "value": ""},
                {"id": "checkbox", "role": "checkbox", "name": "", "element_id": "checkbox", "checked": False},
                {"id": "remove", "role": "button", "name": "Remove", "element_id": "remove"},
            ]
        )
    )
    result = run_steps(
        page,
        [
            {"op": "fill", "role": "textbox", "name": "Text input", "id": "", "value": "Codex sample"},
            {
                "op": "check",
                "read": "value",
                "role": "textbox",
                "name": "Text input",
                "compare": "equals",
                "expected": "Codex sample",
                "clause": "C1",
                "quote": "Codex sample",
                "basis": "literal",
            },
            {
                "op": "check",
                "read": "texts",
                "role": "",
                "name": "",
                "compare": "contains",
                "expected": "Received!",
                "clause": "C1",
                "quote": "Received!",
                "basis": "literal",
            },
            {"op": "click", "role": "button", "name": "Remove", "id": ""},
            {
                "op": "check",
                "read": "present",
                "role": "checkbox",
                "name": "",
                "compare": "equals",
                "expected": 0,
                "clause": "C2",
                "quote": "removes the checkbox",
                "basis": "inferred",
            },
        ],
    )
    assert result["status"] == "PASS"
    assert [item["actual"] for item in result["assertions"]] == ["Codex sample", "Form submitted\nReceived!", 0]
    assert page.clicked == ["remove"]


def test_present_by_id_requires_matching_role_after_id_reuse():
    snapshot = Snapshot(
        "http://example/dynamic",
        "Demo",
        ["It's gone!"],
        controls_from_rows(
            [
                {"id": "n1", "role": "button", "name": "Add", "element_id": "n1"},
            ]
        ),
    )
    # After Remove, id n1 is reused for Add. A checkbox present check must not count that button.
    assert (
        _read(
            snapshot,
            {"read": "present", "id": "n1", "role": "checkbox", "name": ""},
        )
        == 0
    )
    assert _read(snapshot, {"read": "present", "id": "n1", "role": "button", "name": "Add"}) == 1


def test_string_equals_ignores_trailing_newlines():
    assert compare("error: file not found: missing.txt\n", "equals", "error: file not found: missing.txt")
    assert compare("ok", "equals", "ok")
    assert not compare("other\n", "equals", "error: file not found: missing.txt")
