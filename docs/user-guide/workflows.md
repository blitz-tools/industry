# Build workflows

The intended workflows end-to-end: how a build goes from a search box
to a saved plan of record, and why the pieces fit the way they do.
Each step names the control it uses.

The short version: **everything is set before Calculate, nothing is
edited after Render.** The planner is a planning surface; the saved plan
is a document. Changes to a saved plan are either a marking (a small,
in-place amendment) or a re-plan (a new plan) — never an edit of the
calculation itself.

## Plan a build

Start at **Industry → Planner**.

1. **Find a target** — search the buildable catalog by name. The
   results badge each product with blueprint ownership from the live
   syncs. *Match From Inventory* narrows the list to what the
   corporation can already build from owned blueprints.

2. **Set the target count** — the stepper beside the target accepts
   +/− clicks or a typed number (press Enter). Quantities are
   planning-phase inputs: the count rounds up to whole runs and jobs
   everywhere downstream, so it is set here, once.

3. **Plan participants** — who the plan may assign work to. The main
   character's corporation scopes the default pool (every member in);
   other-corporation characters are included per plan and need a
   distribution step before their jobs can install. Skill gates and
   per-character time multipliers resolve against this pool.

4. **Plan facilities** — where each activity runs. The Structures
   registry supplies one default per activity; the planner can
   override per plan without touching the registry. Every number the
   plan shows multiplies against these: material requirements (ME
   rig), job durations (TE rig + hull), install cost (system cost
   index × facility tax). **Coverage chips** (#438): when the
   selection leaves a family the chain builds uncovered, the
   selector says so at selection time — naming the best alternative
   among the other registrations (its ME percent at its security
   class), or stating that no rig of the facility's size class
   exists at all (a Sotiyo can never cover drones — a hull-size
   fact, not a fitting choice).

5. **Markets — sell side and buy side** — where the product would
   sell, and (separately) where materials would be sourced. The
   Markets page's enabled set supplies both lists (The Forge is the
   sell-side default while enabled); the choices ride the plan's
   links and saved state. The buy side defaults to the sell-side
   market — split them to price materials at the hub you would
   actually buy from (minerals in Jita, build and sell elsewhere).
   The estimated sell price, profit readout, and build-vs-buy
   verdicts that consume them land with the market panel.

6. **Material sources** — where the stock meters count from. The
   default is every corp office hangar and container in them;
   personal hangars opt in per character per location. Narrowing to
   the local build system is the normal move — the acquisition table
   shows where stock sits either way, so what is not in place is
   visible as a move. A source can instead be staged as a **buffer**
   (the `buf` tick beside the row): its stock shows per material line
   as where-to-find hints — never counted, on any meter — until you
   move it into a counted source (the home container). Buffering is
   the holding stage: see what is available, move what you want
   counted.

7. **Calculate** — resolves the full chain: phases from raw
   terminators to the target, per-node runs and jobs, the stage states
   (ready / missing inputs, with the gating reason), blueprint
   coverage, install cost, per-participant time, and the raw-material
   acquisition table with coverage meters.

## Tune the deal

The calculated page's Reverse chain section carries the deal: each
node's row names who builds it, and the **Distribution** control in
the chain's tools strip sets how the suggestion spreads the work.
The position you pick is also the **job-shape posture**: each node's
dealt shape — how its runs split into install jobs — follows it
through a profit-loss threshold, and every surface (the acquisition
table, the wave install sheets, the stock meters, the multibuy
export) bills the shape the deal deals.

- **Profit** concentrates work on the builders whose skills build
  fastest — the efficiency-weighted deal, everything in-corp — and
  takes free parallelism only: job shapes whose per-job roundings sum
  to the fewest-jobs bill and that need no new blueprint copies.
- **Balanced** deals even across the pool under a profit-loss
  threshold: parallel shapes may spend up to ~5% of the plan's
  estimated profit on their extra per-job roundings and copy costs
  (a settings-tunable constant). Unmeasurable costs or margins keep
  the free shapes — the posture never spends blind.
- **Throughput** fills every available build slot — even-split
  round-robin at maximum parallelism, regardless of upfront costs.

Clicking a character's chip on a node toggles them in or out of that
node's split, and the wall-time readout beside the control shows the
schedule consequence of every change. The deal pins at export with
the plan, and the export re-resolves the chain billing the dealt
shapes — so the plan of record's numbers match what the jobs quote
in game.

### The character chips' reach flags

A chip may carry a small flag beside the name. Each flag answers one
question: **can this character install this node's jobs from where
they are right now, without traveling?** The app compares their
synced current system against the node's pinned facility system (a
gate-path jump count) and the remote-install range their skills
grant — five jumps per level of the pool's remote skill, capped at
25 (Supply Chain Management for manufacturing, Scientific Networking
for research-pool work like copying and invention, Remote Reactions
for reactions):

- *(no flag)* — **same-system**: they sit in the facility's system.
- **in-range** — within their remote range: the install works
  remotely, as dealt.
- **out-of-range** — farther than their skills grant: the job waits
  until they travel into range.
- **location-unknown** — no synced location for them yet.
- **unreachable** — no gate path exists between the two systems.

The flags are information, never gates: an out-of-range character
still joins the deal and can be toggled in — the marker only says
whether the install needs a trip first. A character out of the
plan's corporation carries the **out-of-corp** flag instead (they
need the distribution step). Because facilities are pinned per
activity, the same character can read in-range on one node and
out-of-range on another in the same plan.

## Mark what to buy instead of build

The calculated page's Market panel carries build-vs-buy verdicts at
the chosen markets — and the verdicts are actionable before Render.
Each verdict row carries its authoritative **Build/Purchase** chip
beside the recommendation, and the panel's bulk chips flip the set:

- **Apply buy verdicts** marks every still-Build commodity whose
  verdict says Buy for purchase — never the target.
- **Reset to Build** clears every purchase marking.

A purchase-marked node's build demand drops out of the acquisition
table, its own requirement joins it as a purchase line, and the deal
skips it — purchased commodities never install, so the wall-time
readout follows the marking. Every chip is a native link: the page
re-renders per click, and the markings ride the plan's links and the
export form. At Render the markings pin onto the plan, and the plan
detail owns the chips from there.

## Mark what to move instead of build

The Reverse chain's node rows carry a third acquisition action beside
the deal: **Move from buffer**. When a staged buffer holds a node's
output, the row names the staged count and offers the chip — clicking
it marks the requirement satisfied by moving the staged stock from the
buffer into the input home:

- Nothing builds and nothing buys: the node's build demand drops out
  exactly like a purchase marking, and the requirement joins the
  acquisition table as a **move line** (never a purchase line — the
  multibuy shopping list excludes it).
- The buffer's where-to-find hint names where the stock sits; the
  line reads short until the stock lands in the input home, exactly
  like any acquisition row.
- The plan still **bills the move** at the buy market's ask walk —
  as-if-purchased — so the profit and the realized P&L never read
  warehouse stock as free inputs. (The realized ledger's imputed line
  carries it; a future buffer ledger reconciles actual stock costs
  against it.)
- An **ore-composed plan's** raw minerals bill the same
  as-if-purchased line: the compressed-ore purchase is bought across
  the campaigns (one stacked bill, never a per-plan tag), and the
  refined minerals return with no wallet entry of their own — so each
  plan's P&L imputes its full mineral requirement at the pinned buy
  market's ask walk, the buffer rule's twin. A raw-composed plan
  never imputes (its minerals are ordinary purchases the tags
  account for), and a move-marked row stays the move rule's own.
- **The realized overrides the estimate**: a tag naming a mineral
  covers that type's quantity (the imputed demand nets per type);
  a tag naming a compressed ore covers the minerals its refined
  yield produces at the plan's own refining context. The imputation
  steps aside for whatever the tags actually cover — never
  double-counting, never a free input either.
- The chip offers when the buffer covers the node's output; a partial
  buffer reads the held count without a chip. The marked state
  releases with a click, and the marking pins at Render like the
  purchase markings do.

The same action carries on every requirement surface — **raw lines
and invention inputs too**, keyed per type:

- The acquisition table's raw-material lines offer **Move from
  buffer** when the staged buffer covers the full requirement (the
  node-level rule; a partial buffer keeps the where-to-find hint as
  the read). Marking is a flavor on the line, never a collapse: the
  requirement and its meter never move — only the acquire path reads
  satisfied-from-the-buffer, the shopping list drops it, and the
  realized ledger's imputed line bills it as-if-purchased. Clicking a
  chip lands back at its own row; the **Move all from buffer** chip
  beside the measured-against list sets every fully-covered line in
  one shot.
- The Invention tab's input rows (the datacores; a T3 relic) carry the
  same chip against the **ceiling bill** — the haul target the move
  satisfies, never the per-attempt expected count the columns read.
  A moved input never joins the ⚗ invention-inputs list or the buy
  export, and the marking survives every recompute (the invention
  loop's re-bill included) until released.
- On the plan detail the chips are working toggles beside each row's
  acquire path; the Market panel's raw-gap rows read the move flavor
  too, so no surface says "buy this" for a line nothing buys.

## Render the plan

The **Render plan** button (▤, green highlight) on the calculated page
snapshots the resolved chain as a new plan of record: participants,
facilities, material sources, every node's quantities and calculation,
and the acquisition lines, all pinned at export. Roster changes,
registry edits, and stock movements never move a saved plan — the
snapshot is what was true at save time.

The plan starts as a **draft**. **Approve** (✓) settles it: the
plan's input demand joins the Hauling screen's pickup bill while the
clock stays unstamped — the gathering state, where you buy and haul
the materials to their home locations. **Activate** (▶) stamps the
clock when the materials have arrived (or the plan activates when its
first job installs — approval is the preferred path, never a gate;
a draft can still activate directly). The **complete** action —
the tick observing every job's timer done (the in-game delivery may
still be pending), or the owner's manual close-out — moves it to
**sales**: the build is finished and the sell-down tracks against the
target counts. Sold out, the plan finishes automatically (final
ledger tagging only); **archive** is the manual retirement after
that.

## Work with saved plans

**Industry → Plans** lists the working plans with their pool, status,
and snapshot counts, and manages them in bulk through the workflow
view: the bar's actions enable only for the transitions the
selection's states can actually take (the lifecycle map — approve →
activate → complete → finish → archive, with each state's way back).
Select any rows (the
header checkbox selects all — the archived panel's rows select
individually) and **Approve** the drafts (their demand joins the
pickup bill while the clock stays unstamped),
**Activate** the drafts and approved plans, **Unapprove** the
approved plans back to draft, **Deactivate** the active
plans, **Complete** the active plans (confirm dialog — the build is
done; the plan moves to sales), **Finish** the sales plans'
sell-down (confirm dialog — the manual close-out for sold work the
attribution missed),
**Abandon** the draft, approved,
active, and
sales plans (confirm dialog — the tagged ledger entries release with
the P&L totals pinned on the record), **Archive** the finished plans,
**Unarchive** the archived ones back to finished, or **Delete** the
abandoned and archived plans (permanent — confirm dialog; the
snapshot rows go with the plan, and a finished plan reaches deletion
only through archive). Each action applies to the applicable part of
the selection, so mixed selections are safe.

Archived plans stay out of the working list: they rest beneath it in
a closed **Archived plans** disclosure that remembers its open state
per browser — expand it to read the retired records (sold out, fully
tagged, their P&L final on the analytics page) and select rows for
**Unarchive**.

A **▲ N d** badge beside a plan's name flags a discovered efficiency
gain — one more of the named blueprint saves about that many days of
wall time at the plan's count (the BPO ladder's top rung). The badge
links the target's capability report for the full obtainment ladder,
and the background refresh keeps it honest against the current pool.
The detail page is the read-only plan of record.

Two buttons change the plan's shape, and they answer different
questions:

- **Copy plan** (⧉, blue) — the same chain back on the calculated
  page, with the same context and no strings attached. Adjust the
  material sources (the common case: the same build fed from a
  different container or hangar) and save — a new, **concurrent**
  plan. The source plan is untouched. This is also the front door for
  running the same build repeatedly on a cadence (the plan-of-plans
  stacking idea: the same weekly deliverable planned four times over a
  month).

- **Branch plan** (⎇, yellow) — the same planning setup back on the
  planner **entry**, with nothing pinned to the outcome: adjust the
  target, count, participants, facilities, or sources, then save as a
  new **sibling** plan. A branch diverges from its origin and keeps it
  — nothing is abandoned, and both plans run concurrently.

- **Re-plan** (⟳, purple) — all the way back to the planner **entry**,
  with the plan's state loaded. The target, count, participants,
  facilities, and sources are all adjustable there, because a re-plan
  is planning again, not editing: the target and count are
  planning-phase inputs, and changing them recomputes the whole chain.
  Rendering from a re-plan **supersedes** the source plan: the old one is
  marked abandoned and points at its replacement, so the history reads
  as a line of succession rather than a pile of near-duplicates. Its
  tagged wallet entries release — free to re-tag against the fork —
  with the realized totals pinned on the abandoned record.

## Mark Purchase⇄Build

Every node row on the plan detail carries a **Build** / **Purchase**
chip, and every phase summary a **Purchase all** / **Build all**
toggle. Marking is the one in-place amendment a saved plan allows:
a purchased node drops out of phase progress and tracks the pool
instead (it is satisfied when the commodity actually sits in the
plan's material sources), and everything only it consumed turns
**unnecessary** — greyed out in the phase tree and the reverse-chain
strip, its raw-material demands gone from the acquisition table. The
purchased commodity itself joins that table as a purchase line.

Two rules keep the math honest:

- The amendment recomputes from the snapshot, so un-marking is
  symmetric — demands return exactly as they were.
- Suppliers **shared** with still-built nodes keep their full planned
  quantities in v1: purchasing an intermediate never shrinks a
  shared parent's requirement (re-deriving a chain around a local
  change is the wave model's job, M9 — never a local patch). Dead
  suppliers — the ones nothing still-built consumes — drop out
  entirely.

A node whose blueprint the pool no longer holds locks to **Purchase**
(the chip is disabled) — the gate re-derives as the pool changes, and
**Purchase all** still marks locked nodes. Marking a chip keeps the
page in place: the viewport does not move, and the phase tree keeps
its expanded/collapsed state.

## Export the shopping list

The **Export plan** button (↗) on the plan header opens the multibuy
shopping list in an overlay: the whole list in a large fixed-width
text box, one `Item Name<TAB>Quantity` line per short acquisition row
— raw gaps against the marking-amended requirement plus purchase
lines — sorted by name. **Copy** puts it on the clipboard for the
in-game multibuy window. (Without scripting, the same button
downloads the list as a `.txt` file.)

## The LP acquisition front

When the target's blueprint is LP-store-only (no producer anywhere in
the SDE) and the pool holds none, the calculated page and the plan
detail gate the target with **BPCs — LP front** instead of the usual
missing-blueprint text, and an **LP acquisition** table joins the page
below the raw-materials table: one row per offer corporation, with the
pooled participants' balance and its per-character breakdown, the best
pinned offer variant as the path (LP + ISK + any item requirements),
and a sufficient / short-N-LP status against that path. Lead time is
"—" for now — the earn rate is gameplay, not synced data.

LP does not convert between corporations, so balances at corporations
without an offer are not actionable paths — those rows stay hidden
until there is a balance story worth showing. Corporation-held LP has
no ESI route (it is visible in-game only); withdrawing it to
characters turns it into character LP the table picks up on the next
sync, and the curated corp-balance entry is a later milestone's
surface. The offer table itself is a curated pin (the Tribal
Liberation Force's Typhoon Fleet Issue Blueprint variants, including
the 200k LP + 200M ISK 10-pack); a store change is a code edit until
the loyalty-store dataset syncs with the world-state band.

## Watch progress

Once saved, a plan tracks itself. A background refresh re-measures
material availability against the plan's pinned sources, matches the
corporation's synced industry jobs to plan nodes (by blueprint,
activity, and facility location), and rolls delivery forward from the
jobs' completed runs — no page load ever waits on ESI.

Jobs install in-game as usual; nothing needs to be filed anywhere.
When a job's blueprint matches a node, it shows on that node —
installer, runs, and time to delivery — and the node moves through
**In progress** and **Ready to deliver** to **Stage complete**. The
matching is a heuristic: a job started before the plan was exported
never matches, and one job claims into at most one plan (the oldest).

Installed jobs also **consume** their inputs: EVE takes a job's
materials at installation, so every requirement surface nets the
consumed share out of its gap — the acquisition table's line reads
*short* only for what genuinely remains to acquire or move, with a
muted *consumed* count beside the meter (progress, never missing
stock). The same term nets out of the multibuy export, the combined
bill, and the invention-input rows (the installed attempts' share of
the datacore bill). A cancelled job's consumption drops with its
claim: the plan must re-acquire those materials to redo the work, so
they read missing again — materials are consumed at job start, and
nothing returns on cancel.

The plan detail carries the state machine as **action glyphs** in
the header — the preferred *next* workflow action in green with its
secondary beside it, changing in place
as the plan moves: **✓ approves a draft** (the plan settles and its
demand joins the pickup bill while the clock stays unstamped — the
gathering state) with **▶ Activate** beside it (direct activation,
skipping the gathering state), **▶ activates an approved plan** when
the materials have arrived, with **↩ Unapprove** back to draft,
**✓ completes an active
plan's build** (the manual close-out for work the observation
missed; confirmed through a dialog — the plan moves to sales and
tracks its sell-down), **✓ finishes a sales plan's sell-down** (the
manual close-out for sold work the attribution missed — contract
sales the transactions join never reads, a shortfall, or the
record's time to close; sold out still finishes automatically), and
**⇲ archives a finished plan** (the ledger's
retirement — reversible). The
higher-level state changes live on the plans list: select rows and
**Activate**, **Deactivate** (the escape hatch when a false positive
flipped a plan early — it stays draft while its jobs still
correlate), or **Abandon** (terminal — never from a finished plan;
its jobs free up for other plans, its tagged ledger entries release
with the totals pinned), and **Unarchive** returns an archived plan
to finished. The tick moves an active plan to sales on its own when
the build is done: every job's timer expired with the claims
covering the plan, or every node satisfied the old way — build nodes
delivered, purchased nodes with the commodity sitting in the pool.

### The wave line and the wait

The plan detail's wave bar keeps the schedule's shape as a fixed
projection — phase segments, the modeled wall — with one live
element: the vertical line. It never advances on the clock. It
crosses a wave only when the sync confirms the prior wave's
deliveries (the same boundary the wave notifications read), and
between crossings it rides the observed jobs' actual windows — a
running job carries the line through its wave's segment. When the
observed work is done, the line turns muted and holds at the wave's
end: the plan is waiting, and the caption says on what ("waiting
1.2 h", the hover naming the anchor and the last jobs sync).

From sales onward the bar reads **realized**: the whole track turns
green — phases and dead zones alike, the completed-plan colour — and
the line parks at the chain end with no wait states. The build is
done; the tracking-era tones (the cyan segments, the muted waiting
line) never render for it, and the **Wave installs tab hides** with
its install sheets (the chain's gating chips recede the same way —
the live "waiting on inputs" language goes).

The completion is a declaration, not an observation: the moment a
plan moves to sales, its build record is stamped complete — every
build node's delivery reads its target, its stage reads Stage
complete — because the product can move into and out of the
containers immediately on delivery, and the sync's lag means the pool
may never observe it. That is exactly why the manual **Complete**
action exists ("we finished the jobs and are moving to sell them"),
and every job-completion bar honors it. The **plans list** follows
the same story: post-build rows swap the build meter for a **units
sold bar** tracking to 100% — sold out is the campaign's finish line,
so finished and archived rows read it full.

**Contract sales join the count** (#480): a plan can carry its
contract association — the Market tab lists the corporation's live
item-exchange contracts whose contents include the plan's target,
and associating one makes its completion payment join the sold bar
beside market sales (units from the contract's contents, ISK from
the payment). The association outlives the listing — a completed
contract prunes from the sync, and the count keeps reading.

The Wave installs tab's pager follows the same gate. The open wave
is the default, its state line reading **landed — deliveries
confirmed**, **in flight — N jobs running**, **work done — N ready,
deliver in-game**, **open — installs now, waiting on you**, or
**gated — waiting on wave N**, with the credited counts beside it
("2 of 5 delivered · 2 running · 1 not installed"). A plan past the
build adds the observed split to its wall tile against the modeled
one — *Actual — work X + wait Y over Z wall* — the end-of-run
accounting of every gap where nothing was running.

A copy tile's install line is a **live remaining-need**, not a pinned
instruction: it re-derives with every refresh against the synced BPC
pool (hover the line for the mechanics). While synced copy work is
running on the tile's blueprint — installed by one of the plan's own
participants — the tile reads **in progress** with the runs in flight
and the delivery time instead of its ask, so a moving count can never
read as a forgotten install; the ask returns when the work lands and
the remaining need re-derives.

A build tile can carry a third blueprint provenance beside the
copied BPC and the direct BPO: **owned stock**. The copy layer nets
each node's copy demand against the owned-BPC pool of its blueprint
type before it provisions anything — a pool that covers the demand
copies nothing (no copy wave exists, and the copy-plan table's
verdict reads **pool** with the covered runs in the **Pool runs**
column), a partial pool covers first and only the shortfall copies.
The tile names the sourced BPC and where it sits; the chain row's
blueprint cell and the Blueprints tab carry the same identification
(pool-backed badge with the sourced copy's live path, the copies'
runs beside the BPO status). The pool reads the owner scope — the
corporation and participants, minus the containers other live plans
exclusively claim — so a BPC anywhere in that scope backs the build
and nothing needs marking at planning time; moving it into the
install hangar is in-game logistics the schedule does not gate on.

While the plan is active, a **Live · 30s** chip rides the bar's
header: the bar re-reads the plan's observation on a timer and
redraws itself in place — the page never reloads, so your scroll,
your tab, and anything you're mid-interaction with (a marking chip,
an open dialog) stay exactly as they were. Click the chip to pause;
clicking back to Live refreshes at once. The cadence is bounded by
the syncs' own (jobs and the refresh tick run every ~5 minutes), so
the bar moves as fast as the world it observes.

### The post-build detail reads money-forward

From sales onward the plan's point changes: the **Market tab loads
by default** (first in the strip, the Reverse chain right behind
it), and its blocks reorder with it — the **realized ledger** (the
P&L tiles and the tagged entries) and the **listings & burn-down**
block (sold against the target, the realized sell rate, the listed
half, days to clear) lead, with the tagging offers beside them. The
estimated economics — the build-vs-buy verdicts, input totals, and
sell-side drift — recede behind a closed *Estimated economics*
disclosure: the record stays readable, the money stays in front.

The summary row above the tabs carries the same shift: a **Net
realized** tile (green or pink by sign) joins the estimate, its
hover carrying the full composition — tagged revenue, install
actual against its estimate, tagged expenses — and the
estimated-vs-realized comparison.

While the plan is selling, the **realization projection** rides
beside the burn-down: the **potential realized gain** at full
sell-through (the plan's output at the campaign's own realized
average against the ledger's cost basis), the **cost recovery** so
far (the wallet's sales money covering that basis — break even at
100%), and the **rate-based timelines** to break even and to full
realization. When the average can't carry the costs — break even
needs more output than the plan builds — the readout says so
plainly: the campaign projects a loss, never reaching the
threshold. The projection composes the ledger's cost basis with
the wallet's ground truth; the ledger's net counts only tagged
revenue, so it reads the untagged gap until the sales are tagged.

The sell-down panels carry their **over-time graphs in the
background**: the sold tile's burn-down climbs behind its
instantaneous count — solid history, a dashed projection at the
realized rate, the fixed 100% line at the top (all the plan's
tracked commodities resolved) — and the cost-recovery tile carries
the proceeds curve against its break-even reference the same way.
To help close the tagging gap, the tagging offers — scoped to this
plan's own life (entries dated after its approval; 20 a page with the
pager carrying the tab) — mark entries
**likely related** — a quiet green tint and a badge on entries whose
wallet transactions sell this plan's target inside the campaign
window (the burn-down's own association) — and **N of M lines
in this plan's bill** on a mixed basket (some lines in the bill,
some not). Buys matching the acquisition bill whole need no mark —
they are the panel's default reads (the offers are already this
plan's own buys); buys matching another campaign's bill whole ride
that campaign's own tab, never this one. The marks are guidance
only; nothing tags itself.

## Close the skill gaps

Start at **Industry → Training** (or a gap report's **Train →** chip,
which lands here with the target and that skill focused).

The skill planner reads one target's required skills — the chain's
eligibility gates, at the max level any node demands — against every
pool character's synced sheet and skill queue. Per character, each row
is one of four states:

- **gap** — the character neither holds nor is training toward the
  requirement.
- **training-short** — the queue progresses past what they hold but
  stops below the requirement.
- **training** — a queued step reaches the requirement; the finish
  date is when it lands (paused queues carry no date).
- held (the count line) — the requirement is already met.

The pool picker matches the gap report's vocabulary, so a Train chip
arrives with the pool it was clicked from intact. The queue itself
syncs in the background with the rest of the character data — a
character whose queue has never synced reads "queue not synced",
never "empty".

The **Efficiency gains** card ranks every training step's worth beyond
eligibility: days cut from the chain's serial time at the visited
count, for the character whose bumped level would head the field on
the nodes they gate. A step saves time only where its character holds
the node's skill gate — closing a gap first (the card above) is what
makes the gain reachable. The ranking is time-side by construction:
the chain math carries no skill term on material quantities today, so
that is what the attempt itself answers. Each character card repeats
their own gains beneath the requirement table.

The **Flat / Distributed** chips pick the plan model. Flat renders
every character's personal eligibility — each card is a complete
individual plan. Distributed assigns each pool-gap skill ONE
suggested trainer (the character who can satisfy it soonest: already
training it, then the queue progressing partway, then the closest
holder) — the work-distribution idea applied to skills, closing every
gate with a fraction of the total training. Delegated rows on other
characters' cards point at the assignee; the assignment table names
who, and on what basis.

Each card also carries a **Train order** where prerequisites matter:
the unheld requirement tree from the SDE's dogma data, ordered
prerequisite-first — a valid training sequence, each step naming what
it unlocks.

Each character plan renders as a **tab** (the plan page's pattern —
the roster can outgrow the row, and the strip scrolls across). The
**Train order** on every card carries a baseline training-time
estimate per step and a wave-style bar sizing each step's share of
the total — at base attributes (20/20), stated on the surface: no
implants, boosters, or remap. The gap report's skill rows carry the
same estimate (the best holder's walk to the requirement) with the
pool total on the group row.

## Run an invention build

A blueprint the corporation does not own an original of is acquired
by **invention**, and an invention-sourced build is as static a plan
as probability allows: everything is pinned at calculation, and the
only dynamic input is the invention **success count** — the binomial
deciding how many attempts it takes to mint the target's BPCs. The
planner surfaces that loop so the plan reads honestly before,
during, and after the inventions run.

**Pin the whole plan at calculation.** The target count, the
decryptor (or none — the base invented BPC's ME/TE/runs are pinned
per product), the confidence target, the roster, and the facilities
are all set before Calculate. The invention plan sizes the attempt
budget at that confidence: the batch card on the Invention tab
reads the attempts, the success target, and the achieved
probability, so the one knob that trades attempts for confidence is
visible and deliberate.

**Move the worst case once.** The acquisition table carries the
invention inputs — the datacores and the pinned decryptor — at the
loop's own budget ceiling: twice the confidence-sized attempt
purchase, approximately the 99% binomial bound. Haul that much from
the holding hangar into the plan's home containers **while the
inventions run**, and the loop never forces a second trip: a re-arm
draws from held stock, and whatever the loop does not consume stays
visible as surplus (the availability meters read their true
percentage — over 100% is honest residue, never a clamped bar).

**Copy, then invent.** The source BPCs are copied from the owned
original on the wave plan's copy track — the copy jobs serialize on
the BPO (one original, one queue), and the copies provision the
same ceiling the attempts budget sanctions. The invention attempts
install in-game off those BPCs: one run per attempt, batched as the
card's setup sheet reads them. Nothing downstream schedules until
the copies deliver — the consuming phase's start waits them out.

**Check the source up front.** The requirement overview's Blueprints
tier states the invention source's status before Calculate — the
summary carries an *invention sources* count beside the chain's
*owned* count, and the tier's Invention group names the source
blueprint: an original (the copy plan invents from its copies),
usable BPCs (each attempt spends one run), or nothing held (the
source renders *Missing* — acquire the original or copies before
the attempts; the calculated plan's Required blueprints section
and the saved plan's **Blueprints tab** carry the same readout,
the tab's invention-sources group reading the pool live so a
mid-flight acquisition shows as it is).

The pending batch card carries the **suggested split** across the
pool's eligible installers: the characters holding the invention's
skill set, each with their **free research slots** (the same slots
the copy jobs occupy, live-read against current scheduling). The
split is capacity-weighted — equal budgets divide evenly, and an
installer already scheduled caps below an even share while the
freest take the remainder; hover for each installer's free slots.
It is guidance, never an assignment: the loop counts installs
regardless of who runs them, so any eligible installer taking any
share of the attempts lands the same batch.

**The deal follows the successes.** When a batch settles, the plan's
install deal re-derives against the BPCs that actually materialized
— same characters, same target, the shape the pool backs. A settled
shortfall shows on the wave: the unbacked job's tile reads *waiting
on BPC supply* with the pool's count, never an executable tile with
no copy behind it. The re-arm buys the remaining attempts at the
pinned confidence and the same inputs (one decryptor for the plan's
life — the loop never escalates on its own), and each delivery
re-restores the backing, with the re-deal notice re-surfacing on
the plan each time.

**Residue reads honestly at the end.** Surplus BPC runs bank for
future plans (the pool is measured inventory — the next plan nets
against it), unconsumed invention inputs return to the visible
surplus, and the acquisition rows re-derive to what the loop
actually consumed once it closes. The projected wall carries the
copy queue's lead — the price of provisioning the worst case up
front — and the wave line's observation gate keeps the live read on
what the sync actually sees, never the model's clock.
