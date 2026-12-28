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


# A reference to marked content: (page object id, stream object id or None for page content, MCID)
Ref = tuple[tuple[int, int], tuple[int, int] | None, int]
# What a stream's text needs from the tree: (stream key, MCID)
_Need = tuple[tuple[int, int] | None, int]


@dataclass
class TextScan:
    """Pages (1-based) with text outside marked content, pages that could not be parsed, and
    pages whose marked-content text is not referenced from the structure tree."""

    untagged: list[int] = field(default_factory=lambda: [])
    unreadable: list[int] = field(default_factory=lambda: [])
    unreferenced: list[int] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class _Outer:
    """Marked content enclosing a stream's content: an artifact, or the innermost MCID."""

    artifact: bool = False
    mcid: _Need | None = None


@dataclass(frozen=True)
class _Result:
    ok: bool
    needs: frozenset[_Need]
    uses_outer: bool  # some text fell through to the enclosing MCID


Memo = dict[tuple[tuple[int, int], bool, bool], _Result]


def _mcid_of(props: Any) -> int | None:
    mcid = get(props, "/MCID")
    if isinstance(mcid, int) and not isinstance(mcid, bool) and mcid >= 0:
        return mcid
    return None


def _scan_stream(
    stream: Any,
    resources: Any,
    key: tuple[int, int] | None,
    outer: _Outer,
    active: frozenset[tuple[int, int]],
    depth: int,
    budget: _Budget,
    memo: Memo,
) -> _Result:
    """Scan one content stream. ``key`` identifies it for /Stm references (None for page
    content). Marked content opened here belongs to this stream; ``outer`` is what encloses
    the ``Do`` that drew it."""
    instructions = pikepdf.parse_content_stream(stream)
    stack: list[tuple[bool, int | None]] = []  # (artifact, mcid) of each open sequence
    needs: set[_Need] = set()
    uses_outer = False
    props: Any = None
    artifacts = 0

    def cover() -> bool:
        """Account for text shown here. False if nothing covers it."""
        nonlocal uses_outer
        if artifacts or outer.artifact:
            return True
        for _, mcid in reversed(stack):
            if mcid is not None:
                needs.add((key, mcid))
                return True
        if outer.mcid is None:
            return False
        uses_outer = True
        return True

    for instr in instructions:
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            continue
        budget.left -= 1
        if budget.left < 0:
            raise ScanLimit("too many operators")
        op = str(instr.operator)
        if op in _SHOW:
            if not cover():
                return _Result(False, frozenset(), False)
        elif op == "BMC" or op == "BDC":
            operands = instr.operands
            tag = operands[0] if operands else None
            artifact = tag == pikepdf.Name.Artifact
            mcid: int | None = None
            if op == "BDC" and len(operands) == 2 and not artifact:
                operand = operands[1]
                if isinstance(operand, pikepdf.Name):
                    if props is None:
                        props = get(resources, "/Properties")
                    operand = get(props, str(operand))
                mcid = _mcid_of(operand)
            stack.append((artifact, mcid))
            artifacts += artifact
        elif op == "EMC":
            if stack:
                artifacts -= stack.pop()[0]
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
            here_artifact = bool(artifacts) or outer.artifact
            here_mcid: _Need | None = None
            for _, m in reversed(stack):
                if m is not None:
                    here_mcid = (key, m)
                    break
            if here_mcid is None:
                here_mcid = outer.mcid
            ctx = _Outer(here_artifact, here_mcid)
            memo_key = (og, ctx.artifact, ctx.mcid is not None)
            res = memo.get(memo_key) if og != (0, 0) else None
            if res is None:
                res = _scan_stream(
                    form,
                    inner,
                    og if og != (0, 0) else None,
                    ctx,
                    active | {og},
                    depth + 1,
                    budget,
                    memo,
                )
                if og != (0, 0):
                    memo[memo_key] = res
            if not res.ok:
                return res
            needs |= res.needs
            if res.uses_outer and not here_artifact and here_mcid is not None:
                # the form's text is covered by the MCID that was open at the Do
                if any(m is not None for _, m in stack):
                    needs.add(here_mcid)
                else:
                    uses_outer = True
    return _Result(True, frozenset(needs), uses_outer)


def scan_text(pdf: pikepdf.Pdf, refs: frozenset[Ref] | None = None) -> TextScan:
    """Find pages whose text-showing operators are not all inside marked content with an MCID
    or an /Artifact, looking inside Form XObjects reached by ``Do``. With ``refs`` (see
    :func:`collect_references`), also find pages whose marked-content text is in an MCID the
    structure tree does not reference for that page (and stream)."""
    result = TextScan()
    budget = _Budget()
    memo: Memo = {}
    for number, page in enumerate(pdf.pages, start=1):
        try:
            if get(page.obj, "/Contents") is None:
                continue
            resources = inherited(page.obj, "/Resources")
            res = _scan_stream(page, resources, None, _Outer(), frozenset(), 0, budget, memo)
            if not res.ok:
                result.untagged.append(number)
            elif refs is not None:
                pg = page.obj.objgen
                if any((pg, stm, mcid) not in refs for stm, mcid in res.needs):
                    result.unreferenced.append(number)
        except ScanLimit:
            raise
        except Exception:
            result.unreadable.append(number)
    return result


def _objgen(obj: Any) -> tuple[int, int] | None:
    if not is_dict(obj):
        return None
    og = obj.objgen
    return None if og == (0, 0) else og


def collect_references(pdf: pikepdf.Pdf, inherit: bool = False) -> frozenset[Ref]:
    """Every (page, stream, MCID) the structure tree points at. An integer /K belongs to the
    nearest ancestor /Pg and to the page's own content; an /MCR needs its own /Pg and may name
    a form with /Stm. With ``inherit``, an /MCR with no /Pg takes the one of its element, as the
    standard says; without it, the caller only trusts what is spelled out. Items without a
    usable page are not references."""
    root = get(pdf.Root, "/StructTreeRoot")
    if not is_dict(root):
        return frozenset()
    refs: set[Ref] = set()
    visited: set[tuple[tuple[int, int], tuple[int, int] | None]] = set()
    # (node, nearest /Pg objgen)
    stack: list[tuple[Any, tuple[int, int] | None, int]] = [(root, None, 0)]
    nodes = 0
    while stack:
        node, pg, depth = stack.pop()
        nodes += 1
        if nodes > MAX_TREE_NODES or depth > MAX_DEPTH * 8:
            raise ScanLimit("structure tree too large or too deep")
        if isinstance(node, bool):
            continue
        if isinstance(node, int):
            if depth > 0 and pg is not None and node >= 0:
                refs.add((pg, None, node))
            continue
        if isinstance(node, pikepdf.Array):
            stack.extend((child, pg, depth + 1) for child in node)
            continue
        if not is_dict(node):
            continue
        og = node.objgen
        if og != (0, 0):
            if (og, pg) in visited:
                continue
            visited.add((og, pg))
        kind = get(node, "/Type")
        if kind == pikepdf.Name.MCR:
            mcid = get(node, "/MCID")
            own = _objgen(get(node, "/Pg")) or (pg if inherit else None)
            if isinstance(mcid, int) and not isinstance(mcid, bool) and mcid >= 0 and own:
                refs.add((own, _objgen(get(node, "/Stm")), mcid))
            continue
        if kind == pikepdf.Name.OBJR:
            continue
        own_pg = _objgen(get(node, "/Pg"))
        kids = get(node, "/K")
        if kids is not None:
            stack.append((kids, own_pg or pg, depth + 1))
    return frozenset(refs)
