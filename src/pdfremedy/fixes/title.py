"""Make sure the document has a real title in XMP and Info, shown in the title bar."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _heading, _pdfminer, _title
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._util import get, is_dict, is_true
from pdfremedy.fixes.lang import existing_lang


def _text(value: Any) -> str | None:
    """A PDF string or XMP value as ``str``, or None for other types or undecodable text."""
    if isinstance(value, str):
        return value
    if isinstance(value, pikepdf.String):
        try:
            return str(value)
        except Exception:
            return None
    return None


def _form(metadata: Any) -> str:
    """See ``_title.title_form``; ``ok`` when there is no readable packet to judge."""
    if not isinstance(metadata, pikepdf.Stream):
        return "ok"
    try:
        return _title.title_form(metadata.read_bytes())
    except Exception:
        return "ok"


DOUBT = "title-doubt"  # Context.cache: the _title.Doubt of the title that was kept


def _doubt(pdf: pikepdf.Pdf, ctx: Context, title: str) -> _title.Doubt | None:
    """Why the title that is kept looks wrong. Never raises and changes nothing."""
    try:
        why = _title.title_doubt(title)
        if why is None and _title.names_years(title) and bounds_of(pdf, ctx).problem([0]) is None:
            why = _title.title_doubt(title, *_pdfminer.first_page_lines(ctx.source))
    except Exception:
        return None
    if why is None:
        return None
    found = _title.Doubt(title, why)
    ctx.cache[DOUBT] = found
    return found


def _alts(metadata: Any, fallback: str | None) -> dict[str, str]:
    """``dc:title`` alternatives by language. Without an ``rdf:Alt``, the value pikepdf read
    counts as the default one."""
    found: dict[str, str] = {}
    if isinstance(metadata, pikepdf.Stream):
        try:
            found = _title.alt_titles(metadata.read_bytes())
        except Exception:
            found = {}
    if not found and fallback is not None:
        found = {"x-default": fallback}
    return found


class TitlePass:
    """Give the document a title that a person can recognise.

    PDF/UA-1 7.1 wants a title in XMP (``dc:title``) and ``DisplayDocTitle`` true. A good
    existing title is kept, from ``dc:title`` or Info /Title; placeholders such as
    "Microsoft Word - doc1.docx" or the file name do not count. ``--title`` overrides
    everything.

    Text that stands out on page 1 is only a suggestion in the report, since about a quarter of
    such guesses were wrong in the corpus. It is written in one case: the structure tree has
    exactly one H1 or Title, and that heading is the same text, on page 1, in the largest font
    size of the page (``_heading``). A heading that is alone on page 1 where nothing stands out
    is only suggested.

    ``dc:title`` must be a list of alternatives by language (``rdf:Alt``). Some producers write
    plain text, which 7.1-9 rejects; the same title is then written again in the right form,
    unless that would lose other texts.
    A ``title`` element in no namespace makes the packet invalid, so it is taken out when it
    only repeats the title.

    ``dc:title`` has one entry per language. If the default entry is a placeholder or missing
    and an entry for the document's language is good, that one becomes the default; other
    entries are never changed. If only entries in other languages are good, nothing is
    written and the report says so.

    ``dc:title`` and Info /Title are kept equal and other XMP content is preserved. Writing
    them needs a valid /Lang, since a title in an unknown language trades one failure for
    another. Without it only ``DisplayDocTitle`` is set, and only for a good existing
    ``dc:title``. Malformed XMP is left alone and reported.
    """

    name: ClassVar[str] = "title"
    rules: ClassVar[tuple[str, ...]] = ("7.1-8", "7.1-9", "7.1-10")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        done = self._apply(pdf, ctx)
        if not _bare_properties(pdf):
            return done
        note = Note(
            "The XMP metadata has properties with no namespace, which makes it invalid; "
            "a reader may not find the title."
        )
        return replace(done, pending=(*done.pending, note))

    def _apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        stem = ctx.source.stem
        pending: list[Note] = []
        explicit = None if ctx.options.title is None else _title.validate_title(ctx.options.title)

        # ---- read everything first; touch nothing until the picture is clear
        metadata = get(pdf.Root, "/Metadata")
        if metadata is not None and not isinstance(metadata, pikepdf.Stream):
            return _stop("/Metadata is not a stream; left alone.")
        if metadata is not None:
            try:
                head = metadata.read_bytes()
            except Exception:
                head = b""
            if _title.has_dtd(head):
                return _stop("The XMP metadata has a DTD, which XMP does not allow; left alone.")
        info = pdf.trailer.get("/Info")
        if info is not None and not is_dict(info):
            return _stop("/Info is not a dictionary; left alone.")
        prefs = get(pdf.Root, "/ViewerPreferences")
        if prefs is not None and not is_dict(prefs):
            pending.append(Note("/ViewerPreferences is not a dictionary; DisplayDocTitle not set."))
        prefs_ok = prefs is None or is_dict(prefs)
        try:
            meta = pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False, strict=True)
            try:
                dc_raw = _text(meta["dc:title"])
                dc_present = True
            except KeyError:
                dc_raw, dc_present = None, False
        except Exception as e:
            return _stop(f"The XMP metadata could not be read ({type(e).__name__}); left alone.")
        info_raw = _text(get(info, "/Title"))
        alts = _alts(metadata, dc_raw)
        form = _form(metadata)
        if "x-default" in alts:
            dc_raw = alts["x-default"]
        elif alts:
            dc_raw = None  # entries in other languages only

        dc_good = dc_raw is not None and _title.is_good_title(dc_raw, stem)
        info_good = info_raw is not None and _title.is_good_title(info_raw, stem)
        lang = existing_lang(pdf)
        title: str | None = None
        source = ""
        if explicit is not None:
            title, source = explicit, "--title"
        elif dc_good and dc_raw is not None:
            title, source = _title.normalize_title(dc_raw), "XMP"
        elif lang is not None and not dc_good:
            primary = lang.split("-", 1)[0].lower()
            others = {
                k: v for k, v in alts.items() if k != "x-default" and _title.is_good_title(v, stem)
            }
            match = next((v for k, v in others.items() if k.split("-", 1)[0] == primary), None)
            if match is not None:
                title, source = _title.normalize_title(match), f"the {primary!r} XMP entry"
            elif others and not info_good:
                pending.append(
                    Note(
                        "dc:title has titles in other languages but none for the document "
                        f"language ({lang!r}); left alone. Use --title."
                    )
                )
                return PassResult((), tuple(pending))
        if title is None and info_good and info_raw is not None:
            title, source = _title.normalize_title(info_raw), "Info"

        changes: list[Note] = []
        show_ok = is_true(get(prefs, "/DisplayDocTitle"))

        # a title the person gave is theirs to judge
        doubt = None
        if explicit is None and title is not None:
            doubt = _doubt(pdf, ctx, title)

        if lang is None:
            # the same title given by a person counts as keeping it
            kept = dc_raw is not None and title == _title.normalize_title(dc_raw)
            if dc_good and title is not None and kept:
                if prefs_ok and not show_ok:
                    _set_display_doc_title(pdf, prefs)
                    changes.append(Note("Set DisplayDocTitle to true."))
                if info_raw != title or dc_raw != title or form != "ok":
                    pending.append(
                        Note("Title metadata is not in sync and needs a valid /Lang; use --lang.")
                    )
            else:
                pending.append(Note("A title needs a valid /Lang first; use --lang."))
            return PassResult(tuple(changes), tuple(pending), doubt)

        if title is None:
            too_much = bounds_of(pdf, ctx).problem([0])
            if too_much is not None:
                pending.append(
                    Note(f"No usable title; page 1 has too much content to read ({too_much}).", 1)
                )
                return PassResult((), tuple(pending))
            try:
                lines, height = _pdfminer.first_page_lines(ctx.source)
            except Exception as e:
                pending.append(
                    Note(f"No usable title and page 1 could not be read ({type(e).__name__}).", 1)
                )
                return PassResult((), tuple(pending))
            candidate = _title.pick_candidate(lines, height, stem)
            if candidate is not None and _heading.confirms(pdf, ctx, candidate):
                title, source = _title.normalize_title(candidate), "the only main heading"
                doubt = _doubt(pdf, ctx, title)  # as the next run will judge it
            else:
                suggestion = _heading.suggestion(pdf, ctx, candidate)
                if suggestion is None:
                    pending.append(
                        Note(
                            "No usable title, and no text on page 1 clearly stands out as one.",
                            1,
                        )
                    )
                else:
                    pending.append(
                        Note(
                            f"No usable title. Page 1 suggests '{suggestion}'; to use it, run "
                            f"again with --title '{suggestion}'.",
                            1,
                        )
                    )
                return PassResult((), tuple(pending))

        if form == "unclear" and explicit is None:
            pending.append(
                Note(
                    "dc:title is not in the form XMP asks for and holds more than one text or "
                    "unknown markup; left alone. Use --title to replace all of it."
                )
            )
            return PassResult((), tuple(pending))

        # ---- write
        if dc_raw != title or not dc_present or form != "ok":
            try:
                with pdf.open_metadata(
                    set_pikepdf_as_editor=False, update_docinfo=False, strict=True
                ) as m:
                    if form != "ok":  # pikepdf would keep parts of the wrong form
                        del m["dc:title"]
                    m["dc:title"] = title
            except Exception as e:
                pending.append(Note(f"dc:title could not be written ({type(e).__name__})."))
                return PassResult((), tuple(pending))
            if dc_present and dc_raw == title:
                changes.append(Note(f"Rewrote dc:title {title!r} in the form XMP asks for."))
            else:
                changes.append(Note(f"Set dc:title to {title!r} (from {source})."))
            if _form(get(pdf.Root, "/Metadata")) != "ok":
                pending.append(Note("dc:title is still not in the form XMP asks for."))
        if _drop_bare_titles(pdf, None if explicit is not None else title):
            changes.append(Note("Removed copies of the title that made the XMP metadata invalid."))
        if info_raw != title:
            pdf.docinfo["/Title"] = title
            changes.append(Note(f"Set Info /Title to {title!r} (from {source})."))
        if prefs_ok and not show_ok:
            _set_display_doc_title(pdf, prefs)
            changes.append(Note("Set DisplayDocTitle to true."))
        return PassResult(tuple(changes), tuple(pending), doubt)


def _bare(pdf: pikepdf.Pdf, title: str | None) -> tuple[bytes | None, bool]:
    """See ``_title.drop_bare_titles``. Nothing for a packet that cannot be read."""
    metadata = get(pdf.Root, "/Metadata")
    if not isinstance(metadata, pikepdf.Stream):
        return None, False
    try:
        packet = metadata.read_bytes()
        return (None, False) if _title.has_dtd(packet) else _title.drop_bare_titles(packet, title)
    except Exception:
        return None, False


def _drop_bare_titles(pdf: pikepdf.Pdf, title: str | None) -> bool:
    packet, _ = _bare(pdf, title)
    if packet is not None:
        pdf.Root.Metadata.write(packet)
    return packet is not None


def _bare_properties(pdf: pikepdf.Pdf) -> bool:
    packet, left = _bare(pdf, None)
    return left or packet is not None


def _set_display_doc_title(pdf: pikepdf.Pdf, prefs: Any) -> None:
    if prefs is None:
        pdf.Root.ViewerPreferences = pikepdf.Dictionary(DisplayDocTitle=True)
    else:
        prefs["/DisplayDocTitle"] = True


def _stop(message: str) -> PassResult:
    return PassResult(pending=(Note(message),))
