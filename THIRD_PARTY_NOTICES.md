# Third-party references, credit & notices

The central record of every external source this project references,
draws knowledge from, or fetches content from — kept here so credit
survives beyond issue threads (owner direction 2026-12-09: give credit
where it is due, in the obvious places, centrally and durably; #188's
license review set the pattern and #196's sweep completes the umbrella).

The [GPLv3 LICENSE](LICENSE) covers this repository's source code only;
CCP's game data, icons, and trademarks remain CCP's (see the CCP row
below).

## Prior art & community references

Work that reviews an external implementation or community documentation
credits it here **and** in the provenance comments of the modules that
pin anything drawn from it (the dated-dogma convention in
`app/facilities.py` is the pattern). Facts and formulas are referenced;
code and prose are not copied unless this file records that a license is
carried.

| Source | License | What it contributed |
| ------ | ------- | ------------------- |
| **Triff.tools** — the owner's prior ore calculator. Source: <https://github.com/NarcisussX/Triff.Tools-Source> | GPL-3.0-or-later (its `LICENSE` / `LICENSE_POLICY.md`) | #188's ore purchase calculator: the reprocessing yield-formula structure, the LP/greedy mix-solve approach, and the per-batch yield constants cross-checked as golden values. The 2026-12-10 rare-ore class: the low-market-volume set (Spodumain, Bezdnacine, Rakovene, Talassonite) follows its compressed-ore planner's "Ignore low-market-volume (Spod/Bezd/Rako/Talas)" toggle, and the moon rarity tiers read as plain families per its calculator's R4–R64 grouping. None of its code is imported; the implementing engine is written fresh against the SDE and dogma, with this credit pinned in its provenance docstring. |
| **EVE University wiki** — <https://wiki.eveuniversity.org/> | CC BY-SA 4.0 (wiki content) | The published reprocessing formula and its worked example, cross-checked against live dogma in #188's planning pass. Facts referenced only; no text reproduced. |
| **Janice** — <https://janice.e-351.com/> | Public calculator; no code or content taken | Its compress calculator's effective-rate-plus-item-list shape informed #188's data model. |

## Data sources

| Source | Terms | Notes |
| ------ | ----- | ----- |
| **fuzzwork SDE dump** — <https://www.fuzzwork.co.uk/dump/> | CCP-derived data (see the CCP row); dumps provided and hosted by fuzzwork | Historical credit: the `sde_*` mirror's upstream until #294 (2026-12-15) moved it to CCP's own SDE-over-HTTP API (`sde.evetech.net`); per-table exports also served pre-implementation verification (e.g. #188's dogma pins). |
| **fuzzwork lpstore dataset** — <https://www.fuzzwork.co.uk/lpstore/> | CCP-derived data (see the CCP row) | Historical credit: the M15 LP offers family's source until #358 (2026-12-15) went first-party — the store list from the SDE mirror (`npcCorporations.lpOfferTables`), the offers from ESI's public loyalty route. |
| **images.evetech.net** | Community image proxy — attribution review pending under #196 | The app renders type icons from this proxy (#196 records it for the notices review). |
| **CCP hf / EVE Online** — ESI, EVE SSO, the SDE, and all game names, data, icons, and marks | CCP Developer License Agreement; "EVE", "EVE Online", "CCP", and all related logos and images are trademarks or registered trademarks of CCP hf. *This app is an independent third-party application and is not affiliated with, endorsed, or sponsored by CCP hf.* | ESI, SSO, and SDE usage falls under CCP's Developer License Agreement; anyone self-hosting with their own SSO client ID accepts that agreement themselves on the EVE Developers Portal. The full CCP notice work (UI footer, LICENSE preamble alignment, privacy policy) is #196's scope; this row anchors the essentials. |

**Dependency notices** — the copyright notices and license texts of the
pip and bundled-web-asset dependencies, generated via `pip-licenses`,
land here with #196.

## Maintenance rule

When a module pins a constant, formula, approach, or interpretation
drawn from an external source, its provenance comment names the source
and license, **and this file gains or updates the row**. New references
are recorded here as soon as planning draws on them — before any code
lands — so the registry is the standing credit of record, not a
retrofit.
