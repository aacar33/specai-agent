# Swag Labs storefront

Target ID: saucedemo

## Product context

URL: https://www.saucedemo.com/

Swag Labs is a demonstration storefront. A shopper signs in, chooses catalogue items and reviews the order before completing checkout.

## Test environment

Use the public Sauce Labs demo account `standard_user` with password `secret_sauce`. Each scenario starts in a new browser session on the sign-in page with an empty cart. Sign in within each scenario that needs the storefront. When a scenario continues from an earlier outcome of the same requirement, rebuild that earlier state in the scenario, then prove only its own outcome.

Each distinct checkable outcome is its own scenario under that requirement. The requirement passes when every scenario planned for it passes.

The catalogue fixtures are **Sauce Labs Backpack** and **Sauce Labs Bike Light**. The cart badge appears in the cart control's accessible name, such as `Cart, 2 items` when two products are in the cart and `Cart, 1 items` when one remains. When checkout needs customer information, use the fictitious first name `Alex`, last name `Sample`, and postal code `12345`. The checkout scope ends at the order overview.

## Access

```access
{
  "workspace": {
    "network": true,
    "timeout_seconds": 120,
    "install_timeout_seconds": 600,
    "seed": []
  },
  "budget": {"probe_calls": 24, "test_steps": 16, "scenarios_per_requirement": 3}
}
```

## Requirements

- SWAG-01. Signing in with the demo account opens the Products page.
  The catalogue includes Sauce Labs Backpack and Sauce Labs Bike Light.
- SWAG-02. Opening Sauce Labs Backpack from Products shows a product detail
  page titled Sauce Labs Backpack. Choosing Back to products returns to Products.
- SWAG-03. Adding Sauce Labs Backpack and Sauce Labs Bike Light from Products
  sets the cart badge to 2. The cart contains exactly those two distinct
  products, each with quantity 1.
- SWAG-04. With both fixture products in the cart, removing Sauce Labs
  Backpack leaves only Sauce Labs Bike Light at quantity 1 and changes the
  cart badge to 1. Continue Shopping from that cart returns to Products.
  Opening the cart again shows the same remaining item and quantity.
- SWAG-05. Starting checkout with Sauce Labs Backpack in the cart opens
  Checkout: Your Information. Choosing Continue with all customer fields
  blank keeps the shopper on that page and displays "Error: First Name is required".
- SWAG-06. Starting checkout with Sauce Labs Backpack in the cart and
  submitting the fictitious customer details opens Checkout: Overview.
  The overview contains only Sauce Labs Backpack, with quantity 1.
