"""Look for text that is not inside marked content, with guards for hostile files."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict

MAX_FORM_DEPTH = 8
MAX_OPERATORS = 5_000_000  # per document
MAX_TREE_NODES = 2_000_000
_SHOW = frozenset({"Tj", "TJ", "'", '"'})


class ScanLimit(Exception):
    """The content is too large or too deep to scan safely."""


@dataclass
class _Budget:
    left: int = MAX_OPERATORS


@dataclass
class TextScan:
    """Pages (1-based) with text outside marked content, and pages that could not be parsed."""

    untagged: list[int] = field(default_factory=lambda: [])
    unreadable: list[int] = field(default_factory=lambda: [])


def _is_mcid(props: Any) -> bool:
    mcid = get(props, "/MCID")
    return isinstance(mcid, int) and not isinstance(mcid, bool) and mcid >= 0


def _scan_stream(
    stream: Any,
    resources: Any,
    covered: int,
    active: frozenset[tuple[int, int]],
    depth: int,
    budget: _Budget,
) -> bool:
    """True if every text-showing operator is covered. ``covered`` counts the enclosing
    marked-content sequences that have an MCID or are artifacts."""
    instructions = pikepdf.parse_content_stream(stream)
    stack: list[bool] = []
    good = covered
    props: Any = None
    for instr in instructions:
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            continue
        budget.left -= 1
        if budget.left < 0:
            raise ScanLimit("too many operators")
        op = str(instr.operator)
        if op in _SHOW:
            if good == 0:
                return False
        elif op == "BMC" or op == "BDC":
            operands = instr.operands
            tag = operands[0] if operands else None
            ok = tag == pikepdf.Name.Artifact
            if op == "BDC" and len(operands) == 2 and not ok:
                operand = operands[1]
                if isinstance(operand, pikepdf.Name):
                    if props is None:
                        props = get(resources, "/Properties")
                    operand = get(props, str(operand))
                ok = _is_mcid(operand)
            stack.append(ok)
            good += ok
        elif op == "EMC":
            if stack:
                good -= stack.pop()
        elif op == "Do" and len(instr.operands) == 1:
            name = instr.operands[0]
            if not isinstance(name, pikepdf.Name):
                continue
            form = get(get(resources, "/XObject"), str(name))
            if not isinstance(form, pikepdf.Stream) or get(form, "/Subtype") != pikepdf.Name.Form:
                continue
            og = form.objgen
            if og != (0, 0) and og in active:
                continue  # a form that draws itself adds no new text
            if depth >= MAX_FORM_DEPTH:
                raise ScanLimit("forms nested too deeply")
            inner = get(form, "/Resources")
            if not is_dict(inner):
                inner = resources
            if not _scan_stream(form, inner, good, active | {og}, depth + 1, budget):
                return False
    return True


def scan_text(pdf: pikepdf.Pdf) -> TextScan:
    """Find pages whose text-showing operators are not all inside marked content with an MCID
    or an /Artifact, looking inside Form XObjects reached by ``Do``."""
    result = TextScan()
    budget = _Budget()
    for number, page in enumerate(pdf.pages, start=1):
        try:
            if get(page.obj, "/Contents") is None:
                continue
            resources = inherited(page.obj, "/Resources")
            if not _scan_stream(page, resources, 0, frozenset(), 0, budget):
                result.untagged.append(number)
        except ScanLimit:
            raise
        except Exception:
            result.unreadable.append(number)
    return result


def has_marked_content_reference(pdf: pikepdf.Pdf) -> bool:
    """True if the structure tree references marked content (an integer /K or an /MCR)."""
    root = get(pdf.Root, "/StructTreeRoot")
    if not is_dict(root):
        return False
    visited: set[tuple[int, int]] = set()
    stack: list[tuple[Any, int]] = [(root, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_TREE_NODES or depth > MAX_DEPTH * 8:
            raise ScanLimit("structure tree too large or too deep")
        if isinstance(node, bool):
            continue
        if isinstance(node, int):
            if depth > 0:
                return True
            continue
        if isinstance(node, pikepdf.Array):
            stack.extend((child, depth + 1) for child in node)
            continue
        if not is_dict(node):
            continue
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                continue
            visited.add(og)
        if get(node, "/Type") == pikepdf.Name.MCR:
            if isinstance(get(node, "/MCID"), int):
                return True
            continue
        if get(node, "/Type") == pikepdf.Name.OBJR:
            continue
        kids = get(node, "/K")
        if kids is not None:
            stack.append((kids, depth + 1))
    return False
