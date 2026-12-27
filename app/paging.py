"""The windowed numbered pager (M12's capability surface, generalized
2026-12-06 to every paginated table): the current page with a couple of
neighbours, first and last anchored, "…" for the gaps, and decade jump
chips — any page within a few steps of a chip, never a wall of 100+
page links."""

from collections.abc import Sequence
from urllib.parse import urlencode


def pager_window(page: int, pages: int, span: int = 2) -> list:
    """The numbered pager's page set: the current page with `span`
    neighbours, anchored by first and last, "…" markers for the gaps —
    plus DECADE jump chips, every 10th page of the half the viewer is
    in (the first half's decades — up to the middle — while browsing
    the front; the back half's once the middle is reached, owner
    direction 2026-12-03: coarse jumps relative to the total, so any
    page sits within five steps of a chip, and reaching the middle
    swaps in the back half's ladder rather than re-showing the front's).
    The decade step doubles on very long tables (10 → 20 → 40 …) to
    cap the chip count; short tables (≤ 9 pages) list every page."""
    if pages <= 9:
        return list(range(1, pages + 1))
    numbers = {1, pages, page}
    for offset in range(1, span + 1):
        numbers.add(min(pages, page + offset))
        numbers.add(max(1, page - offset))
    mid = pages / 2
    if page < mid:
        # The first half's ladder: every 10th page up to the middle.
        low, high = 10, min(pages - 1, int(mid))
    else:
        # The back half's ladder: the decades past the first half's.
        low, high = (int(mid) // 10 + 1) * 10, pages - 1
    step = 10
    while (high - low) // step + 1 > 9 and step < 10_000:
        step *= 2  # 10, 20, 40, 80 … — widen the step, not the chips
    numbers.update(
        number for number in range(low, high + 1, step) if 1 < number < pages
    )
    window: list = []
    previous = 0
    for number in sorted(numbers):
        if number - previous > 1:
            window.append("…")
        window.append(number)
        previous = number
    return window


def pager_entries(
    page: int,
    pages: int,
    base: str,
    params: Sequence[tuple[str, str]] = (),
    *,
    param: str = "page",
    fragment: str | None = None,
) -> list[dict]:
    """pager_window as the template's render list: one entry per chip
    ({label, href, current}) with {gap: True} markers for the ellipses.
    `params` are the carried query pairs (filters, sort, the character
    selection) so paging never drops the viewer's state; the page
    number rides last under `param` (a surface sharing a page with
    another pager names its own — the plan detail's tag offers read
    `tag_page`), and `fragment` lands the page at its anchor (the
    #317 scroll-reset lesson: paging a section stays at the
    section)."""
    entries: list[dict] = []
    for entry in pager_window(page, pages):
        if entry == "…":
            entries.append({"gap": True})
            continue
        query = urlencode([*params, (param, entry)])
        href = f"{base}?{query}"
        if fragment:
            href = f"{href}#{fragment}"
        entries.append(
            {
                "label": entry,
                "href": href,
                "current": entry == page,
            }
        )
    return entries
