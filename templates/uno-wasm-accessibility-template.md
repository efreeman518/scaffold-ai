# Template - Uno WASM Accessibility Tree (Uno 7.0) (Phase 5c/5d)

| | |
|---|---|
| **Generates** | Production code in `src/UI/{Project}.Uno/`: `Infrastructure/AccessibilityStateSync.cs` (attached behavior), implicit styles in `Styles/AppStyles.xaml`, `Platforms/WebAssembly/WasmScripts/{app}-accessibility.js`; tree tests in `tests/Test.PlaywrightUI/Uno/AccessibilityTreeTests.cs` when the browser tier is selected (otherwise `HANDOFF.md` records the tree check as not run) |
| **Requires** | An Uno 7.0.x WASM target, [../skills/ui-uno-platforms.md](../skills/ui-uno-platforms.md) |
| **Phase** | With the Uno WASM head (5c); tree tests in 5d |
| **Protocol** | Tests-after. Production code for every user: never behind a test flag or `#if` test symbol. |

---

## Gaps to close

The tree appears when a screen-reader user presses Uno's "Enable accessibility" element (`#uno-enable-accessibility`); tests press it too. Uno documents `FeatureConfiguration.AutomationPeer.AutoEnableAccessibility = true` as a testing switch with a runtime cost: in production only as a recorded decision with the cost measured. Every Uno 7.0 WASM app closes the gaps below, since they reach every screen-reader user. Each is a GR-08 temporary exception, its code comment giving the upstream Uno issue or PR (where none is known, the app's own tracking issue), the reason and the removal condition (Uno.Sdk 7.1 stable or later, then recheck), validated by a browser test comparing the tree (names, roles, Tab order, keys, 200% and 400% zoom) with a baseline:

- **Positions on 7.0.x are wrong.** Uno 7.0 places each element relative to its immediate parent, missing a non-semantic ancestor's offset from the same arrange pass, so screen-reader focus rectangles and clicks from element bounds land on the wrong control. No app-side fix: a known gap until 7.1 (unoplatform/uno PR 26242); tests follow Tree tests below.
- **First enable hides the node.** Uno reports every element as off screen and re-evaluates it when enabled state changes, hiding the node until the next layout move, which a menu item or command-enabled button never gets. Evaluate the peer once at `Loading` (`InvalidatePeer`) so the first value settles before layout positions the node.
- **TextBlocks.** A plain TextBlock joins the tree only if it has text when it joins, so text bound later is never read, and re-adding it lands out of reading order. Naming a TextBlock keeps it in the tree, but Uno then exposes it as a role-less or `group` element: name it after its own text from construction (an implicit style with an attached behavior), and, in a same-origin script under `WasmScripts`, drop the `group` role and set `data-uno-standalone-text="true"` only on elements Uno marks `elementtype="TextBlock"` (a MutationObserver), leaving real groups alone, so Uno writes the text as content.
- **Enter and Space activate twice.** Uno's button, link, combo box and check box elements activate themselves and Uno's document key handler passes the same key to the focused control again, so a toggle undoes itself. Stop the key at the body for those elements.
- **State Uno does not keep current.** A closed ComboBox reports its selection only while open (carry the selected text in `AutomationProperties.HelpText`); a TextBox does not raise the IsReadOnly change; focusability is fixed when the control is created, so a control enabled later stays out of the Tab order until the change is raised.
- **Live regions announce twice.** Uno announces a live TextBlock through its own announcer; remove the element's `aria-live` only where that duplicate reproduces, and check with a screen reader that each update is announced once.

## Tree tests

Tests focus `#uno-enable-accessibility` and press Enter, as a keyboard user does, then find controls by role and name. On 7.0.x they act through keyboard focus and keys (`locator.focus()` then `press('Enter')`, or Tab order) or through the test bridge, never through `click()`, which clicks the element's wrong bounds.
