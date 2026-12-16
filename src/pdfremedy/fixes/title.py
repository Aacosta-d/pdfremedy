"""Make sure the document has a real title in XMP and Info, shown in the title bar."""

from __future__ import annotations

from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _pdfminer, _title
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


class TitlePass:
    """Give the document a title that a person can recognise.

    PDF/UA-1 7.1 wants a title in XMP (``dc:title``) and ``DisplayDocTitle`` true. A good
    existing title is kept, from ``dc:title`` or Info /Title; placeholders such as
    "Microsoft Word - doc1.docx" or the file name do not count. Otherwise the most prominent
    text at the top of page 1 is used, only if one block clearly stands out.

    ``dc:title`` and Info /Title are kept equal and other XMP content is preserved. Writing
    them needs a valid /Lang, since a title in an unknown language trades one failure for
    another. Without it only ``DisplayDocTitle`` is set, and only for a good existing
    ``dc:title``. Malformed XMP is left alone and reported.
    """

    name: ClassVar[str] = "title"
    rules: ClassVar[tuple[str, ...]] = ("7.1-8", "7.1-10")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        stem = ctx.source.stem
        pending: list[Note] = []

        # ---- read everything first; touch nothing until the picture is clear
        metadata = get(pdf.Root, "/Metadata")
        if metadata is not None and not isinstance(metadata, pikepdf.Stream):
            return _stop("/Metadata is not a stream; left alone.")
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

        dc_good = dc_raw is not None and _title.is_good_title(dc_raw, stem)
        info_good = info_raw is not None and _title.is_good_title(info_raw, stem)
        title: str | None = None
        source = ""
        if dc_good and dc_raw is not None:
            title, source = _title.normalize_title(dc_raw), "XMP"
        elif info_good and info_raw is not None:
            title, source = _title.normalize_title(info_raw), "Info"

        changes: list[Note] = []
        show_ok = is_true(get(prefs, "/DisplayDocTitle"))

        if existing_lang(pdf) is None:
            if dc_good and title is not None:
                if prefs_ok and not show_ok:
                    _set_display_doc_title(pdf, prefs)
                    changes.append(Note("Set DisplayDocTitle to true."))
                if info_raw != title or dc_raw != title:
                    pending.append(
                        Note("Title metadata is not in sync and needs a valid /Lang; use --lang.")
                    )
            else:
                pending.append(Note("A title needs a valid /Lang first; use --lang."))
            return PassResult(tuple(changes), tuple(pending))

        if title is None:
            too_much = bounds_of(pdf, ctx).problem([0])
            if too_much is not None:
                pending.append(
                    Note(f"No good title, and page 1 has too much content to read ({too_much}).", 1)
                )
                return PassResult((), tuple(pending))
            try:
                lines, height = _pdfminer.first_page_lines(ctx.source)
            except Exception as e:
                pending.append(
                    Note(f"No good title and page 1 could not be read ({type(e).__name__}).", 1)
                )
                return PassResult((), tuple(pending))
            title = _title.pick_candidate(lines, height, stem)
            if title is None:
                pending.append(
                    Note("No good title, and no text on page 1 clearly stands out as one.", 1)
                )
                return PassResult((), tuple(pending))
            source = "page 1"

        # ---- write
        if dc_raw != title or not dc_present:
            try:
                with pdf.open_metadata(
                    set_pikepdf_as_editor=False, update_docinfo=False, strict=True
                ) as m:
                    m["dc:title"] = title
            except Exception as e:
                pending.append(Note(f"dc:title could not be written ({type(e).__name__})."))
                return PassResult((), tuple(pending))
            changes.append(Note(f"Set dc:title to {title!r} (from {source})."))
        if info_raw != title:
            pdf.docinfo["/Title"] = title
            changes.append(Note(f"Set Info /Title to {title!r} (from {source})."))
        if prefs_ok and not show_ok:
            _set_display_doc_title(pdf, prefs)
            changes.append(Note("Set DisplayDocTitle to true."))
        return PassResult(tuple(changes), tuple(pending))


def _set_display_doc_title(pdf: pikepdf.Pdf, prefs: Any) -> None:
    if prefs is None:
        pdf.Root.ViewerPreferences = pikepdf.Dictionary(DisplayDocTitle=True)
    else:
        prefs["/DisplayDocTitle"] = True


def _stop(message: str) -> PassResult:
    return PassResult(pending=(Note(message),))
