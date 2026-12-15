# Deal Hunter — DESIGN.md

Single source of truth for Deal Hunter's visual system, tokens, typography, geometry, and interaction rules. All UI changes in `web/static/index.html`, `web/static/admin.html`, `web/site_config.py`, and `web/app.py` must derive values from this document.

## 1. Art Direction & Visitor Job

- **Product:** Real-time Turkish price & genuine-discount index (27 stores, 25K+ products) + Budget PC Recommender ("PC Bulucu").
- **Visitor Job:** Scan prices fast, distinguish genuine discounts from inflated/fake discounts at a glance, filter by hardware specs or apparel category, and jump to the store or build a balanced PC within budget.
- **Visual Direction:** **USWDS-inspired Civic Utility** — high-contrast, flat, razor-sharp typography, zero decorative fluff, zero emojis, zero pulsing status dots, strict Light (default) and Deep Federal Navy Dark parity.

## 2. Color Roles & Tokens

### Light Mode (Default — `:root`)
| Token | Value | Role |
| --- | --- | --- |
| `--bg` | `#f5f6f7` | Page canvas |
| `--surface` | `#ffffff` | Cards, topbar, sidebar, modals |
| `--surface-2` | `#eff1f3` | Inset controls, secondary buttons, subtle badges |
| `--surface-3` | `#dfe1e2` | Hover fill |
| `--border` | `#dfe1e2` | Default 1px structural divider |
| `--border-strong` | `#c6cace` | Control & card border |
| `--border-hover` | `#71767a` | Interactive hover border |
| `--navy` | `#162e51` | 4px top civic header accent stripe |
| `--primary` | `#005ea2` | Primary CTAs, active tabs, active filter chips |
| `--primary-hover` | `#1a4480` | Primary hover fill |
| `--primary-ink` | `#ffffff` | Text on `--primary` |
| `--focus-ring` | `#2491ff` | 2px accessible `:focus-visible` outline |
| `--text` | `#1b1b1b` | Primary ink (WCAG AAA on `#ffffff`) |
| `--text-2` | `#3d4551` | Secondary body ink |
| `--muted` / `--muted-2` | `#565c65` | Metadata, labels, counts (WCAG AA+ 6.7:1) |
| `--green` / `--green-text` | `#00a91c` / `#007a14` | Genuine discount, savings, live sync |
| `--amber` / `--amber-text` | `#e5a000` / `#8a5a00` | All-time low (ATL), special edition |
| `--red` / `--red-text` | `#d54309` / `#b50909` | Fake discount warning, out of stock, destructive actions |

### Dark Mode (`:root[data-theme="dark"]`)
| Token | Value | Role |
| --- | --- | --- |
| `--bg` | `#0b1623` | Page canvas |
| `--surface` | `#132236` | Cards, topbar, sidebar, modals |
| `--surface-2` | `#1b2f4a` | Inset controls |
| `--surface-3` | `#243d5e` | Hover fill |
| `--primary` / `--primary-hover` | `#73b3e7` / `#97c8f0` | Primary CTAs & active states |
| `--primary-ink` | `#08121e` | Text on `--primary` |
| `--text` / `--text-2` | `#f0f4f8` / `#d2deeb` | Primary & secondary ink |
| `--muted` / `--muted-2` | `#a9aeb1` / `#c5d1de` | Metadata & labels |

## 3. Typography & Hierarchy

- **UI Font:** `"Public Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`
- **Numeric / Price Font:** `"JetBrains Mono", ui-monospace, monospace` with `font-variant-numeric: tabular-nums`
- **Product Card Reading Order:**
  1. **Current Price** (`1.18rem`, `700`, `tabular-nums`, `--text`) + **Discount Badge** (high-contrast semantic pill)
  2. **Product Title** (`0.84rem`, `600`, 2-line clamp, `--text`)
  3. **Store & Category Metadata** (`0.70rem`, `600`, `--muted`)
  4. **Primary CTA ("Ürüne Git")** + Secondary ("Grafik")

## 4. Layout & Geometry

- **Radii:** `--radius: 4px`, `--radius-sm: 4px`, `--radius-xs: 3px` (sharp USWDS civic geometry; admin-configurable `4–24px`).
- **Single Category Selector:** `#catRibbon` is the sole category selector (never duplicate dropdowns; hidden on `watchlist` and `builder`).
- **Viewport Matrix:** Mobile (`360–640px`, 2-col product grid, safe-area aware, pinch-zoom disabled), Tablet (`641–980px`), Desktop (`981–1480px`), Ultrawide (`1480px` centered container).

## 5. Interaction, Motion & Accessibility Rules

- **Tactile Press Feedback:** Every interactive control (`.btn`, `.tab`, `.chip`, `.cat-pill`, `.theme-toggle-btn`, `.pcb-chip`, `.pcb-prof-btn`, `.pcb-run-btn`, `.star-btn`) must respond to pointer press with `:active { transform: scale(0.97); }`.
- **Keyboard Accessibility:** All interactive elements must display a crisp `2px solid var(--focus-ring)` outline with `2px` offset on `:focus-visible`.
- **No AI Slop:**
  - Zero Unicode emojis in UI chrome (enforced by `tests/test_search_engine.py`).
  - Zero pulsing/blinking status dots (`pulseDot` forbidden).
  - Zero decorative gradients or glowing shadows.
- **Reduced Motion:** Honor `@media (prefers-reduced-motion: reduce)` by disabling transitions and transforms cleanly.
- **File Uploads (`/admin`):** Always provide a visible drag-and-drop zone with drag-over highlight, client-side validation & clear rejection feedback, loading state, and live preview.
