# Deal Hunter — DESIGN.md

Single source of truth for Deal Hunter's visual system, tokens, typography, geometry, and interaction rules. All UI changes in `web/static/index.html`, `web/static/admin.html`, `web/site_config.py`, and `web/app.py` must derive values from this document.

## 1. Art Direction & Visitor Job

- **Product:** Real-time Turkish price & genuine-discount index (27 stores, 25K+ products) + Budget PC Recommender ("PC Bulucu").
- **Visitor Job:** Scan prices fast, distinguish genuine discounts from inflated/fake discounts at a glance, filter by hardware specs or apparel category, and jump to the store or build a balanced PC within budget.
- **Visual Direction:** **Warm Editorial Minimalist** (StockX / Airbnb / Stripe craft) — warm off-white stone canvas (`#f8f7f4`), deep charcoal primary ink (`#141413`), emerald genuine-deal & warm coral ATL accents, airy borderless/soft-shadow product cards, `Plus Jakarta Sans` + `JetBrains Mono` typography, zero AI-slop clichés, and warm obsidian Dark Mode parity.

## 2. Color Roles & Tokens

### Light Mode (Default — `:root`)
| Token | Value | Role |
| --- | --- | --- |
| `--bg` | `#f8f7f4` | Warm off-white editorial page canvas |
| `--surface` | `#ffffff` | Cards, popovers, modals |
| `--surface-2` | `#f2f0eb` | Warm stone inset controls, subtle pills |
| `--surface-3` | `#e8e5de` | Hover fill |
| `--border` | `rgba(20, 20, 19, 0.08)` | Hairline structural divider |
| `--border-strong` | `rgba(20, 20, 19, 0.14)` | Interactive control border |
| `--border-hover` | `rgba(20, 20, 19, 0.30)` | Interactive hover border |
| `--primary` | `#141413` | Deep editorial charcoal primary CTAs & active tabs |
| `--primary-hover` | `#2c2b29` | Primary hover fill |
| `--primary-ink` | `#ffffff` | Text on `--primary` |
| `--focus-ring` | `#141413` | 2px accessible `:focus-visible` outline |
| `--text` | `#141413` | Primary charcoal ink (WCAG AAA on `#ffffff`) |
| `--text-2` | `#3f3e3a` | Secondary body ink |
| `--muted` / `--muted-2` | `#6b6a65` / `#575651` | Metadata, labels, counts (WCAG AA+) |
| `--green` / `--green-text` | `#0a7d4f` / `#06603c` | Genuine discount, savings, live sync |
| `--amber` / `--amber-text` | `#d94e1f` / `#b53b12` | All-time low (ATL), hot deal accent (warm coral) |
| `--red` / `--red-text` | `#c92a2a` / `#a51d1d` | Fake discount warning, out of stock, destructive actions |

### Dark Mode (`:root[data-theme="dark"]`)
| Token | Value | Role |
| --- | --- | --- |
| `--bg` | `#111110` | Warm obsidian page canvas |
| `--surface` | `#1a1917` | Cards, modals |
| `--surface-2` | `#23221f` | Inset controls |
| `--surface-3` | `#2d2c28` | Hover fill |
| `--primary` / `--primary-hover` | `#f5f4f0` / `#e5e3dc` | Primary CTAs & active states |
| `--primary-ink` | `#111110` | Text on `--primary` |
| `--text` / `--text-2` | `#f5f4f0` / `#d6d3cb` | Primary & secondary ink |
| `--muted` / `--muted-2` | `#9c9990` / `#b5b2a8` | Metadata & labels |

## 3. Typography & Hierarchy

- **UI Font:** `"Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`
- **Numeric / Price Font:** `"JetBrains Mono", ui-monospace, monospace` with `font-variant-numeric: tabular-nums`
- **Product Card Reading Order ("Ferah Vitrin Kartı"):**
  1. **Clean Photo Stage** (4:3 for PC hardware with subtle padding, 3:4 vertical lookbook for fashion; hover scale `1.03`)
  2. **Borderless Store & Category Line** (`VATANBİLGİSAYAR · RAM` in understated uppercase/muted tracking — zero boxed pills)
  3. **Product Title** (`0.88rem`, `600`, 2-line clamp, tight editorial tracking)
  4. **Borderless Spec Line** (`RTX 5060 · 8 GB VRAM · 16 GB RAM`) + Semantic Deal Status Pills (only when notable)
  5. **Price + Min History + Single Sleek Action** (`Ürüne Git ↗`); clicking the card itself opens the Price History Chart modal.

## 4. Layout & Geometry

- **Radii:** `--radius: 12px`, `--radius-sm: 8px`, `--radius-xs: 6px`, `--radius-pill: 999px` (admin-configurable `4–24px`).
- **Elevation:** Soft multi-layered micro-shadows (`--shadow-card` / `--shadow-card-hover`) instead of heavy 1px card-in-card borders.
- **Editorial Spotlight Strip:** On unfiltered default views (`pc`, `fashion`, `deals`), display a sleek horizontal strip of top 4 genuine-discount spotlights above the catalog grid.
- **Single Category Selector:** `#catRibbon` is the sole category selector (never duplicate dropdowns; hidden on `watchlist` and `builder`).
- **Viewport Matrix:** Mobile (`360–640px`, 2-col product grid, safe-area aware, pinch-zoom disabled), Tablet (`641–980px`), Desktop (`981–1480px`), Ultrawide (`1480px` centered container).

## 5. Interaction, Motion & Accessibility Rules

- **Tactile Press Feedback:** Every interactive control responds to pointer press with `:active { transform: scale(0.97); }`.
- **Keyboard Accessibility:** All interactive elements display a crisp `2px solid var(--focus-ring)` outline with `2px` offset on `:focus-visible`.
- **No AI Slop:**
  - Zero Unicode emojis in UI chrome (enforced by `tests/test_search_engine.py`).
  - Zero pulsing/blinking status dots (`pulseDot` forbidden).
  - Zero purple/indigo neon gradients or card-in-card border clutter.
- **Reduced Motion:** Honor `@media (prefers-reduced-motion: reduce)` by disabling transitions and transforms cleanly.
- **File Uploads (`/admin`):** Always provide a visible drag-and-drop zone with drag-over highlight, client-side validation & clear rejection feedback, loading state, and live preview.
