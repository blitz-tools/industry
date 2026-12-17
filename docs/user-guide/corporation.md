# Corporation

The **Corporation** section targets exactly one corporation: the one the
[main character](characters.md) belongs to. All characters can be
registered, but the Corporation section follows the main.

## The role gate

Corporation data requires a Director or CEO role — the ESI corporation
endpoints the app calls need it. The overview page (`/corp`) checks the
main's roles and renders an explanatory state on any failure (missing
role, missing scope, dead token) rather than error spam. Sub-pages
redirect to the overview until the gate passes.

Fixing the gate means one of: setting a Director/CEO character as the
main, re-authorizing the main to grant the roles scope, or re-authorizing
a dead token — the overview says which.

## Corporation assets

The corp-wide asset browser — same region → system → structure grouping,
region and category filters, and per-structure pagination as the
character [assets page](assets.md), without the owner column since
everything belongs to the corporation.

**Offices** get special treatment. Rented offices appear in corp assets
as markers; their contents share a container id that is never itself an
asset row. The browser hides the markers from tables and counts, and
instead renders office contents inside a nested **Office** expander at
the station. Marker-only offices (rented, nothing detected inside) stay
listed.

## Corporation blueprints

The corporation's blueprint inventory — originals with ME/TE, copies
with runs — the same columns as the character page. Locations resolve
through the asset snapshot: blueprints report their location as the
office item id, which hops to the parent station.

Filter with the toolbar's selects: **originals vs copies**, the
**type > sub-type** pair from the market tree (pick a type to unlock
its sub-types), and **tech level** (Tech I, faction/storyline, Tech
II, Tech III, capital — the tech bucket derives from the built
product). Every column sorts ascending or descending; the pager
carries the active filter and sort through the pages.

## Corporation jobs

Installed corporation industry jobs, active by default with a history
toggle, with installer names resolved from the tracked roster.

## Wallets

The corporation's wallet divisions and journal (M16). One balance card
per division (division 1 is Master by game rule; the rest carry the
corp's own names — until the main's grant includes the corporation
divisions scope, the cards show numbered fallback labels), and the
journal table below: date, division, reference type, description,
counterparty, the player-provided reason comment where one was entered,
and the signed amount with the running balance.

Filter the journal by division and direction (expenses vs revenue); the
pager carries the active filters. Counterparties resolve through the
tracked roster and the universe cache the journal sync fills — anything
else reads as `#<id>`.

The **Wallet flow — every entry** chart renders below the balance
cards: the wallet's total movement over the last 30 days, always
scaled to the full window — every journal entry, plan-attributed or
not. The same lens rides the Market analytics dashboard, where it sits
beside the plan-attributed P&L (Market → Analytics).

The journal syncs append-only and incrementally: entries are kept even
after ESI's own journal window prunes them (ESI serves a bounded recent
window, roughly a few weeks). The initial sync backfills what ESI still
serves; older history was never fetchable.

**Reconciliation is opt-in.** Each division carries a *Reconcile*
checkbox (off by default — a division stays a pure wallet until it's
checked) and a *Baseline* date: entries dated on or before the baseline
are dismissed from the association without being deleted (the whole
journal stays queryable). Industry fee entries carry the job's id, so a
checked division's fees join the plan that claimed the job — the
journal's **Job** column names the job and its plan, and the plan
detail's Market panel counts the actual install cost against the
estimate (the tile flips to the actual once every claimed job's fees
are recorded). The journal filter's *Job-linked* / *Not job-linked*
options slice on the same join.

**Tagging** associates the reference-less entries — multibuy
purchases, material contracts, sales of plan outputs. From the journal
browser, the **Tag** action on an eligible row opens the tag dialog
(plan picker, note prefilled from the entry's reason comment — an
overlay, so the page never moves until you submit); from a plan
detail's Market panel, the *Realized ledger* block lists recent
unassociated entries with a one-click tag against that plan. Either
surface un-tags with the ✕ (un-dismiss is the same button), and
**Dismiss** marks an entry not-for-reconciliation, reversibly. Job
fees never offer a tag — they associate automatically, and tagging one
would double-count. The realized ledger composes both halves per plan:
actual vs estimated install cost, tagged expenses and returns, and the
net that has landed. Tagging stays open through the sell-down (sales)
and the final tagging (finished); archiving retires it, and abandoning
releases the plan's tags — the freed entries can be re-tagged against
another plan, while the abandoned record keeps its pinned totals. From
a plan's own Market tab, the offers mark entries **likely related** —
entries whose wallet transactions sell that plan's target inside its
campaign window (the burn-down's own association). Guidance only: the
mark never tags, it points.

The journal's and the ledger's **Item** column names what traded: the
wallet transactions join their entries — by the transaction's journal
reference on the buy side, and for sales (where ESI's reference points
at a journal row that never exists) by matching the division,
timestamp, and amount. Each line reads *quantity × item* with the unit
price in its tooltip; taxes and fees carry no item of their own.

Every journal-row surface — the wallet browser, the plan detail's
realized ledger, and its tagging offers — renders the same row facts
through one shared implementation: the division (the corp's own
names), the reference type, the description, the item line, and the
counterparty (rostered characters and synced corporations resolve by
name; anyone else reads as `#<id>`). A change to any of them lands
everywhere at once.

Once a plan's build completes its record freezes: the refresh tick
stops re-measuring it, and the staging containers it claimed —
released at completion — no longer show as its associations.

## Loyalty

The corporation's curated loyalty-point balances and the distribution
workflow. Corporation-held LP has no ESI route (upstream tracker
[esi-issues#1350](https://github.com/esi/esi-issues/issues/1350)), so
the balance is an entry you verify in-game and set here — the issuer
picker lists every corporation the roster has earned loyalty at.
Withdrawing corp LP to a character is gameplay; the **Distribute**
form records it and decrements the balance in the same step (a
distribution beyond the balance is refused — the balance never goes
negative). The distribution history table carries the trail.

Plan surfaces read the curated balance where one exists: the LP
acquisition panel joins it into the pooled participants' balance as a
"Corporation (curated)" line, the same shortfall math as character
points. If the upstream issue resolves, the balance becomes a direct
sync and the entry form retires; the distribution trail stays either
way.
