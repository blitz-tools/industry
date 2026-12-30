# Opportunities

The Market group's scan surface: the buildable items that will sell
at a markup, ranked against one target market. Where the analytics
page looks back at what a campaign actually earned, Opportunities
looks forward — what is worth building next, and where to sell it.

## What the scan does

Each visit runs a fresh scan against the selected **target market**:

- **Buildability** — only items the pool can produce today render by
  default. Behind the **near-miss** toggle sit the items missing only
  skills and/or blueprints — flagged with their gap counts, priced
  like everything else, because a partial with a great markup is a
  training decision, not a tonight-opportunity; the skill-only ones
  (every chain blueprint already held) carry a **Train →** chip into
  the skill planner's per-character plans toward that build. The
  **blueprint** chips slice that set by availability: *owned* keeps
  the items whose chain blueprints the pool already holds (the
  producible rows plus the near-misses missing only skills),
  *missing* keeps the items with a blueprint gap — the acquisition
  decisions. T2 items count their **invention source** as a chain
  requirement: each attempt spends a source-BPC run, so the source
  blueprint — ideally the BPO — must be held with a usable path; a
  source held nowhere is a blueprint gap and the item reads
  *missing*.
- **BPC run coverage** — the Plan chip's count is the market's pace,
  and the pool's copies may not hold that many runs. A run-short row
  is badged (`11/2,360 runs` — the plan-time runs-short vocabulary,
  the binding blueprint named) and carries two Plan chips: the
  achievable count (*now* — what the pool's runs actually cover) and
  the pace (*ideal* — the plan's acquisition story covers the rest:
  more copies off contract, an original, or invention).
- **Input pricing** — the build side prices at the cheapest ask walk
  across every enabled market: each input line at its cheapest
  covering source, install included. Pinning nothing and buying where
  the scan says is the whole point.
- **The sell side** — the target's floor ask. When its book is empty
  but the region still trades the item, the **30-day average** prices
  the row instead, marked `(avg)`: an empty book with flowing demand
  is a listing gap, not a missing market.
- **Liquidity** — the 30-day candles from the target's region (region
  history covers a player structure's flow — history is region-keyed)
  give the turnover, the daily pace, and the **days of supply**: how
  long the current book takes to clear at that pace. A thin, fast book
  absorbs a new listing; a deep, slow one does not. The pace is the
  window's total volume over its width — a no-trade day has no row
  and still counts its zero, the same average the in-game 30-day read
  takes (so a 1-trade month reads 0.03/day, never 1/day).

## The columns

**Build cost** — the per-unit input bill: the cheapest walk across
the enabled markets plus install.

**Sell at** — the target's floor ask, else the 30-day average
(marked `(avg)`).

**Profit** — sell − build, per unit.

**Markup** — **cost-up**: profit over the input bill, never the
sell-down margin. The trap-check is the 30-day volume beside it: a
huge markup on a thin market is a scalp order, not an opportunity.

**30-day volume** — the traded value in ISK: the market's actual
turnover. **Units** and **Units/day** carry the counts and the pace.

**Days of supply** — the book's depth over the market's pace: the
saturation read. A thin, fast book absorbs a new listing; a deep,
slow one does not. Nothing listed reads as zero — a listing gap.

**Plan** — loads the planner at the market's 3-day pace; the
planner's Market panel then prices the full chain with the per-line
where. A run-short row leads with the pool-covered count first —
*Plan ×40 now*, what is actually possible right now — beside the
pace's *ideal*; a near-miss missing only skills carries **Train →**
beside the pace — the skill planner's per-character plans toward
this build.

## The controls

The **target market** chips scan against any enabled hub — the
default is the first enabled player structure, else the trade-hub
reference. The **markup floor** chips (`≥ 10/25/50/100%`) focus the
table on the candidates that clear a bar. The **blueprint** chips
(`any / owned / missing`) slice the table by whether the pool already
holds every chain blueprint: an active slice shows the near-miss rows
(the toggle reads *Shown*), and hiding the near-misses clears the
slice with them, since its rows are the near-misses. The pool the
slice reads is **netted against the campaigns in flight**: the BPC
runs an approved or active plan has claimed are spoken for (you are
already building them), so a fully-claimed BPC set reads as a
blueprint gap — while an original always stays an opportunity
(a BPO builds more, never claimed). Every column
header sorts, and the screen opens at markup descending.

Every control re-runs the scan as an in-place swap: a **Rendering…**
chip names the wait (with a live counter) and the controls lock for
the duration — a second click can never fire a racing scan, and the
newest request always owns the page. The scan itself runs **once per
target per 5 minutes** — the sort, floor, toggle, and slice clicks
re-render over the cached rows instantly; a target change re-scans.
The **Plan** and **Train** chips are the ones that navigate away —
they load the planner and the skill planner, pages of their own.

Unpriced facts render as badges, never guessed numbers: an input no
enabled market lists, or a missing install basis, shows as
*unpriced*; a blueprint whose material bill is the mirror's
placeholder shows as *stub* and never reads as a buildable return; a
copy pool short of the pace's runs shows as *N/M runs* — the
plan-time runs-short vocabulary, the binding blueprint named on
hover.
