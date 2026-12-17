"""Structure-integrity metric: orphan and dangling marked-content IDs.

- orphan: an MCID used by marked content in a page's content stream that no structure
  element references.
- dangling: a structure-tree reference (integer /K or /MCR dict) to an MCID that is not
  present in the page content.

- broken annotation reference: an annotation with a /StructParent whose /ParentTree entry is
  missing, or is not a structure element whose /K holds an /OBJR for that annotation (directly
  or in an array). Annotations of any subtype count; an annotation shared by pages counts once.

Marked content inside form XObjects is out of scope: MCRs with /Stm are skipped.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pikepdf

MAX_DEPTH = 256
MAX_ANNOTS = 500_000  # per document; over it the count is flagged unreliable


@dataclass(frozen=True)
class StructureCounts:
    orphans: int
    dangling: int
    tagged: bool
    content_parse_errors: int = 0
    depth_cap_hits: int = 0
    broken_annot_refs: int = 0

    def to_json(self) -> dict[str, object]:
        return {
            "orphans": self.orphans,
            "dangling": self.dangling,
            "tagged": self.tagged,
            "content_parse_errors": self.content_parse_errors,
            "depth_cap_hits": self.depth_cap_hits,
            "broken_annot_refs": self.broken_annot_refs,
        }


def is_regression(before: StructureCounts, after: StructureCounts) -> bool:
    return (
        after.orphans > before.orphans
        or after.dangling > before.dangling
        or after.broken_annot_refs > before.broken_annot_refs
        or (before.tagged and not after.tagged)
    )


def is_unreliable(c: StructureCounts) -> bool:
    """Counts are not trustworthy when parsing failed or the tree walk hit the depth cap."""
    return c.content_parse_errors > 0 or c.depth_cap_hits > 0


def _page_mcids(page: pikepdf.Page) -> tuple[set[int], bool]:
    mcids: set[int] = set()
    try:
        instructions = pikepdf.parse_content_stream(page)
    except Exception:
        return mcids, True
    props: Any = None
    for instr in instructions:
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            continue
        if str(instr.operator) != "BDC" or len(instr.operands) != 2:
            continue
        operand = instr.operands[1]
        if isinstance(operand, pikepdf.Name):
            if props is None:
                try:
                    props = page.resources.get("/Properties", pikepdf.Dictionary())
                except Exception:
                    props = pikepdf.Dictionary()
            operand = props.get(str(operand))
        if isinstance(operand, pikepdf.Dictionary) and "/MCID" in operand:
            mcid = operand["/MCID"]
            if isinstance(mcid, int):
                mcids.add(int(mcid))
    return mcids, False


def _collect_refs(root: pikepdf.Dictionary) -> tuple[dict[tuple[int, int], set[int]], int, int]:
    """Return (page objgen -> referenced MCIDs, unresolved reference count, depth cap hits)."""
    refs: dict[tuple[int, int], set[int]] = defaultdict(set)
    unresolved = 0
    cap_hits = 0
    visited: set[tuple[int, int]] = set()
    # stack items: (node, inherited /Pg objgen or None, depth)
    stack: list[tuple[Any, tuple[int, int] | None, int]] = [(root, None, 0)]
    while stack:
        node, pg, depth = stack.pop()
        if depth > MAX_DEPTH:
            cap_hits += 1
            continue
        if isinstance(node, bool):
            continue
        if isinstance(node, int):
            if pg is None:
                unresolved += 1
            else:
                refs[pg].add(int(node))
            continue
        if isinstance(node, pikepdf.Array):
            stack.extend((child, pg, depth + 1) for child in node)
            continue
        if not isinstance(node, pikepdf.Dictionary):
            continue
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                continue
            visited.add(og)
        own_pg = node.get("/Pg")
        node_pg = own_pg.objgen if isinstance(own_pg, pikepdf.Dictionary) else pg
        typ = node.get("/Type")
        if typ == pikepdf.Name.MCR:
            if "/Stm" in node:
                continue
            mcid = node.get("/MCID")
            if isinstance(mcid, int):
                if node_pg is None:
                    unresolved += 1
                else:
                    refs[node_pg].add(int(mcid))
            continue
        if typ == pikepdf.Name.OBJR:
            continue
        kids = node.get("/K")
        if kids is not None:
            stack.append((kids, node_pg, depth + 1))
    return refs, unresolved, cap_hits


def _has_objr_for(elem: Any, annot_og: tuple[int, int]) -> bool:
    """True if ``elem``'s /K is an /OBJR for the annotation, or an array holding one."""
    if not isinstance(elem, pikepdf.Dictionary):
        return False
    kids = elem.get("/K")
    items = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
    for item in items:
        if not isinstance(item, pikepdf.Dictionary) or item.get("/Type") != pikepdf.Name.OBJR:
            continue
        target = item.get("/Obj")
        if isinstance(target, pikepdf.Dictionary | pikepdf.Stream) and target.objgen == annot_og:
            return True
    return False


def _broken_annot_refs(pdf: pikepdf.Pdf, root: pikepdf.Dictionary) -> tuple[int, int]:
    """(annotations whose /StructParent does not lead back to them, cap hits)."""
    tree: pikepdf.NumberTree | None = None
    parent_tree = root.get("/ParentTree")
    if isinstance(parent_tree, pikepdf.Dictionary):
        try:
            tree = pikepdf.NumberTree(parent_tree)
        except Exception:
            tree = None
    broken = 0
    seen: set[tuple[int, int]] = set()
    total = 0
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for annot in annots:
            total += 1
            if total > MAX_ANNOTS:
                return broken, 1
            if not isinstance(annot, pikepdf.Dictionary):
                continue
            key: Any = annot.get("/StructParent")
            if not isinstance(key, int) or isinstance(key, bool):
                continue
            og = annot.objgen
            if og != (0, 0):
                if og in seen:
                    continue
                seen.add(og)
            entry: Any = None
            if tree is not None:
                try:
                    entry = tree[int(key)]
                except Exception:
                    entry = None
            if og == (0, 0) or not _has_objr_for(entry, og):
                broken += 1
    return broken, 0


def structure_counts(pdf: pikepdf.Pdf) -> StructureCounts:
    root = pdf.Root.get("/StructTreeRoot")
    if not isinstance(root, pikepdf.Dictionary):
        return StructureCounts(0, 0, tagged=False)
    refs, unresolved, cap_hits = _collect_refs(root)
    orphans = 0
    parse_errors = 0
    for page in pdf.pages:
        used, failed = _page_mcids(page)
        parse_errors += int(failed)
        og = page.obj.objgen
        referenced = refs.get(og, set())
        orphans += len(used - referenced)
        refs[og] = referenced - used  # keep only dangling MCIDs for this page
    dangling = unresolved + sum(len(mcids) for mcids in refs.values())
    broken, annot_caps = _broken_annot_refs(pdf, root)
    return StructureCounts(orphans, dangling, True, parse_errors, cap_hits + annot_caps, broken)


def inspect_pdf(path: Path) -> tuple[int, StructureCounts]:
    """Open ``path`` and return (page count, structure counts)."""
    with pikepdf.open(path) as pdf:
        return len(pdf.pages), structure_counts(pdf)
