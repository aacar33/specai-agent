# SpecAI run issues

Operational log of problems found while bringing public page contracts through SpecAI.
Research notes stay in `ai_test/testing_issues.md`. This file is for concrete run failures and the fix that followed.

Use a new `ISSUE-NNN` for each distinct problem. When the same failure returns, add a run note under the existing issue instead of opening a duplicate.
Timestamps are UTC.

## Open

### ISSUE-008 — Snapshots taken before scenario prerequisites

- **Opened:** 2026-12-12 02:21
- **Updated:** 2026-12-12 03:13
- **Seen:** Sauce Demo runs 4–9; general page contracts
- **Symptom:** Opening URL snapshot (login) was treated as the product control map. Cart, checkout, and detail controls were named before sign-in / cart state existed.
- **Cause:** Page probe recorded the entry page only. Checks were allowed in the same segment as prerequisites.
- **Fix landed:** Page scripting is split into setup then verify. Setup returns only prerequisite actions (or `ready` when the current page is already the check page). The driver advances and snapshots after those actions. Checks are written only against the post-prerequisite snapshot.
- **Status:** Partially confirmed on run 12 (`page-driver-saucedemo-12`): SWAG-01/02/03 passed with setup→snapshot→verify. SWAG-04/05/06 still failed during setup because those requirements packed several page outcomes into one scenario, so setup never reached a single check page.
- **Follow-up:** Keep multi-outcome items as one requirement. Plan one scenario per distinct outcome; the requirement passes when every scenario for it passes. Sauce Demo budget raised to `scenarios_per_requirement: 3`. Planner prompt no longer prefers collapsing every clause into one scenario.
- **Run 13 note (2026-12-12 04:23):** Plan correctly produced 10 scenarios (SWAG-04×3, SWAG-02×2, SWAG-05×2). SWAG-01/02 PASS. SWAG-04/05/06 still NOT_RUN: setup never set `ready` (same symptom; longer prerequisite chains). SWAG-03 executed but failed badge `value equals 2` (actual empty; cart items present checks passed); healer triage hit 900-token length → INCONCLUSIVE (ISSUE-004).
- **Follow-up landed (2026-12-12 23:10):** Setup allows 8 segments; repeated prerequisite answers are rejected. Empty form-value reads are refused (use present/name or texts). Contract states the cart badge lives in the accessible name (`Cart, N items`).
- **Follow-up landed (2026-12-13 01:05):** Plan rejects same-setup catalogue oversplits (SWAG-01×3). After ready, situations that do not require navigation must check assigned clauses before leaving the page (blocks wandering SWAG-01-S3 scripts).

### ISSUE-004 — Healer triage hits the 900-token cutoff

- **Opened:** 2026-12-03 20:28
- **Updated:** 2026-12-12 23:10
- **Seen:** Sauce Demo runs 7, 9, 13 (`page-driver-saucedemo-7`, `page-driver-saucedemo-9`, `page-driver-saucedemo-13`)
- **Symptom:** A real FAIL becomes INCONCLUSIVE. Triage ends with `finish=length` at `max_tokens=900`.
- **Cause:** Healer (Qwen3.5-9B) does not finish the triage JSON inside the budget.
- **Fix landed:** When triage is cut off by length, keep the execution FAIL as `uncertain` with `incomplete` (cause not settled). Do not label it `product_defect`. Do not raise the healer token limit.
- **Status:** Run 14 had stamped `product_defect` on cutoff (too strong). Corrected: cutoff is unsettled cause only. Follow-up gate: `present equals 0` cannot target the product a `leaves only …` clause says remains (SWAG-04-S1 inverted Remove check).

### ISSUE-005 — Cart button name changes after add-to-cart

- **Opened:** 2026-12-04 01:31
- **Updated:** 2026-12-04 13:09
- **Seen:** Sauce Demo run 9 (`page-driver-saucedemo-9`)
- **Symptom:** After adding products the coder still clicks `Cart, empty`. The live control is `Cart, 2 items`. The click is rejected and later answers that reuse `Cart, empty` are blocked by failure memory.
- **Cause:** Accessible name includes the badge count. The model copies the empty-cart name from an earlier list.
- **Fix landed:** Driver treats a name that only gains a count as the same control (`Cart, empty` → `Cart, 2 items`). Failure memory no longer blocks a step that now matches the current snapshot.
- **Status:** Fixed in code; needs a clean Sauce Demo rerun to confirm.

### ISSUE-006 — Id alignment rewrites a next-page name onto this page

- **Opened:** 2026-12-04 01:31
- **Updated:** 2026-12-04 13:09
- **Seen:** Sauce Demo run 9 (`page-driver-saucedemo-9`)
- **Symptom:** SWAG-02 wrote `Back to products` with id `n21`. On Products, `n21` is the footer link `X`. Alignment renamed the step to `X`. The click stayed on the detail page and the Products check failed (expected 1, actual 0).
- **Cause:** `align_controls_from_id` always trusted the id over the written name.
- **Fix landed:** An id only supplies role/name when the written name still matches that control. A mismatched name drops the id so the prefix can run and the next snapshot can supply the real control.
- **Status:** Fixed in code; needs a clean Sauce Demo rerun to confirm.

## Closed

### ISSUE-001 — Fill values rejected unless they appear in the requirement bullet

- **Opened:** 2026-12-03
- **Closed:** 2026-12-03
- **Seen:** First Sauce Demo page run (`page-driver-saucedemo`)
- **Symptom:** `standard_user` / `secret_sauce` fills were rejected even though they are in the contract setup.
- **Fix:** Page grounding uses `focused_context` so account and fixture text from the contract counts.
- **Note:** Closed before run 2.

### ISSUE-002 — Plan-cached snapshot names controls the live driver no longer uses

- **Opened:** 2026-12-03 13:09
- **Closed:** 2026-12-03 13:30
- **Seen:** Sauce Demo run 4 (`page-driver-saucedemo-4`)
- **Symptom:** Coder used `login-button` from the approved plan snapshot. Live driver named the button `Login`. Both names were stored as failures and every scenario was blocked before the browser.
- **Fix:** `ensure_page_snapshot` always captures a live page. It does not reuse `interface["snapshot"]` from the plan.
- **Note:** Run 5 opened with the live 5-control login snapshot.

### ISSUE-003 — Present count ignored the step id when the accessible name was shared

- **Opened:** 2026-12-03 20:28
- **Closed:** 2026-12-03 23:20
- **Seen:** Sauce Demo run 7 (`page-driver-saucedemo-7`)
- **Symptom:** After id→name alignment, present for a product link expected 1 and got 2 (title link and image link share the aria-label).
- **Fix:** When a step has an id, present is 1 if that id is on the page and 0 if it is gone. Empty id still counts by role and name.
- **Note:** Unit-tested; Sauce Demo run 8 SWAG-01/03 present checks with ids passed.

### ISSUE-007 — Cart control missing from the snapshot

- **Opened:** 2026-12-04 00:12
- **Closed:** 2026-12-04 00:19
- **Seen:** Sauce Demo run 8 (`page-driver-saucedemo-8`)
- **Symptom:** SWAG-04/05/06 could not open the cart. The coder clicked the footer link `X` instead. Checkout controls were named while still on Products.
- **Cause:** The cart is an `<a role="button">` with no `href`. The driver only listed `a[href]`. The closed off-screen menu was listed anyway.
- **Fix:** List anchors that have a role or accessible name even without an address. Omit controls whose box is off the page. Contract `test_steps` raised to 16 (runner max).
- **Note:** Cart appears as `Cart, empty` / `Cart, N items` on later snapshots. Run 9 still failed on ISSUE-005/006 after that.

## Template

```md
### ISSUE-NNN — Short title

- **Opened:** YYYY-MM-DD HH:MM
- **Updated:** YYYY-MM-DD HH:MM
- **Closed:** YYYY-MM-DD HH:MM
- **Seen:** product, run dir
- **Symptom:** what failed
- **Cause:** why (if known)
- **Fix / next:** what changed, or what to do
- **Status:** open | fixed in code | closed
```
