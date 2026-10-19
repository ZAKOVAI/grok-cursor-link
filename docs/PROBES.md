# Measured timings

`lib/gc_gate.py` reads this file (or `$GROK_CURSOR_PROBES`) to size the hold for a gated command. Without it the hold falls back to 60 s.

- **Hook ceiling:** Cursor waited the full 90 s without killing a hook with `timeout: 120`. Ceiling ≥ 90 s.
- **2b: yes.** After a deny ends the turn, Cursor fires the `stop` hook and auto-submits its `followup_message`, so an expired hold can be resumed once approved.
- **Assistant round trip (Away mode decide):** 10 trials, p95 = 17.72 s. Hold = p95 + 30, rounded up = 48 s, under the ceiling.

Re-measure on your own setup and edit the two numbers above if your assistant answers slower. Set `"hold"` in `~/.grok-cursor/config.json` to override.

## Model picker (Cursor 3.25.9, probed 2026-10-18)

Probed on gc-scratch-1 only, then restored (Grok 4.7, effort High, context 256K, Fast off). Fixture: `tests/fixtures/dom/model-picker/3.25.9.json`.

**Layout.** The trigger opens the current model's parameters menu. There is no per-row Edit button, and no Max toggle in any menu.

| Element | Selector |
| --- | --- |
| Trigger | `.composer-bar[data-composer-id=<id>] button.vscode-model-picker__trigger` (`aria-haspopup=menu`, `aria-expanded` true/false; text = model + effort, e.g. "Grok 4.7 High"). The menu points back with `aria-labelledby=<trigger id>`; the trigger has no `aria-controls` |
| Parameters menu | `[data-testid=selected-model-parameters-submenu-menu]`: rows Fast (`menuitemcheckbox`, `aria-checked`), Context, Effort, Model (`menuitem[aria-haspopup=menu]`, label then value) |
| Effort | `[data-testid=parameter-submenu-effort]`, then `[data-testid=parameter-submenu-reasoning_effort]`: one `menuitem` per level. The live 3.25.9 UI (checked again 2026-10-18) uses `parameter-submenu-effort`. The first probe recorded `parameter-submenu-reasoning_effort`; that id stays as the fallback |
| Context | `[data-testid=parameter-submenu-context]`: one `menuitem` per size |
| Active effort / context | `.ui-model-picker__param-check` inside the row |
| Model list | `[data-testid=selected-model-list-submenu]`: search `input[placeholder="Search models"]` (focused on open, filters as you type), groups Auto / Cursor Models / Other Models / Add Models |
| Model row | `[role=menuitem][data-testid=model-item-<slug>]` containing `[data-model-picker-item-name=<slug>]`; text = name + that model's default effort |
| Active model | `.ui-model-picker__item-check` inside the row |
| Auto | `[data-testid=auto-mode-select]` (never clicked) |

`data-focused` and `data-is-selected` only mean hover, never the active value.

**Click method.** JS `element.click()` works for the trigger, the submenu rows and the options. A trusted `Input.dispatchMouseEvent` press (`cdp_press`) on the trigger did not open the menu from closed. Close by clicking the trigger again. A CDP Escape key event did not close it without focus emulation.

After choosing an effort or context option the parameters menu stays open. After choosing a model the menu closes itself.

**Read-back.** The trigger text updates 17-44 ms after a model or effort click, but not for context (context is not in the trigger text). The check mark is correct on the next open. `cursorDiskKV` `composerData:<id>` -> `modelConfig` (`{modelName, maxMode, selectedModels[0].parameters: context, reasoning_effort, fast}`, read-only, exact `WHERE key = ?`, about 1 ms) did **not** change within 8 s for a model switch, nor within 90 s for an effort switch. The DB is not a live read-back source; it lags by more than 90 s or is written later (likely on send or close). Read back from the check mark and the trigger text.

**Timing.** Trigger to parameters menu: 12-23 ms. Submenu render after its row click: 1-73 ms (the model list is the slowest).

**Cmd+/** (`composer.openModelToggle`) with the composer focused opens the same parameters menu and the model list together (64 ms) with the search box. Cmd+Shift+/ was not tested.

## Provider settings (Cursor 3.25.9, probed 2026-10-18)

Probed read-only in the idle `gc-probe` window. The gear and the Models row were clicked. The two OpenAI toggles were not clicked. Their live on/off state was not in the text this probe could read, so `provider` finds them by label at run time and does not record a checked state here.

| Element | Selector |
| --- | --- |
| Open settings | `a.action-label.codicon-settings-gear[aria-label="Open Cursor Settings"]`. JS `element.click()`. Close the editor tab whose `aria-label` contains `Cursor Settings` via `.tab-close` or `.codicon-close` |
| Models row | `.cursor-settings-sidebar-cell-label` whose text is `Models`; click its parent `div.cursor-settings-sidebar-cell.cursor-settings-sidebar-nav-cell` |
| Pane scroller | `.cursor-settings-pane-outer-wrapper` (`scrollTop = scrollHeight`, then `scrollIntoView()` on the `API Keys` heading). Not the workbench, and not `.cursor-settings-sidebar` |
| Use OpenAI API Key | leaf text `Use OpenAI API Key`, then the nearest `[role=switch]` / checkbox. `aria-checked` is the state. The password input on that row is the key field and is never read |
| Override OpenAI Base URL | leaf text `Override OpenAI Base URL`, then the nearest switch. The text or url input on that row is the base URL field. Its value is never printed |
| Model row switch | `[role=switch][aria-label="<name> enabled"]` |

`provider use` turns both switches on and replaces the base URL from `provider.<name>.base_url`. `provider cursor` turns both switches off and leaves the field text alone.
