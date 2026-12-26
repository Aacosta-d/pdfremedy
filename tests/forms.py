"""Small PDFs with form fields."""

from __future__ import annotations

from typing import Any

import pikepdf
from builders import add_page, new_pdf, set_info, set_xmp, text_at
from pikepdf import Array, Dictionary, Name, String


class Form:
    """A one-page tagged document whose widgets each sit alone in a ``Form`` element."""

    def __init__(self, content: str = "", *, lang: str | None = "en") -> None:
        self.pdf = new_pdf()
        self.page = add_page(self.pdf, f"/Artifact BMC\n{content}\nEMC" if content else "")
        self.root = self.pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
        self.doc = self.pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name.Document, P=self.root, K=Array())
        )
        self.root.K = self.doc
        self.nums: list[Any] = []
        self.root.ParentTree = self.pdf.make_indirect(Dictionary(Nums=Array()))
        self.pdf.Root.StructTreeRoot = self.root
        self.pdf.Root.MarkInfo = Dictionary(Marked=True)
        self.pdf.Root.AcroForm = Dictionary(Fields=Array())
        if lang:
            self.pdf.Root.Lang = String(lang)
        set_info(self.pdf, "Request form")
        set_xmp(self.pdf, dc__title="Request form")
        self.pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True)
        self.page.obj.Tabs = Name.S
        self.page.obj.Annots = Array()

    def widget(self, rect: tuple[float, float, float, float], **keys: Any) -> pikepdf.Object:
        """A widget annotation on the page, inside its own ``Form`` element."""
        key = len(self.nums) // 2
        look = self.pdf.make_stream(
            b"", Type=Name.XObject, Subtype=Name.Form, BBox=Array([0, 0, 10, 10])
        )
        annot = self.pdf.make_indirect(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.Widget,
                Rect=Array(list(rect)),
                F=4,
                P=self.page.obj,
                StructParent=key,
                AP=Dictionary(N=look),
                **keys,
            )
        )
        self.page.obj.Annots.append(annot)
        elem = self.pdf.make_indirect(
            Dictionary(
                Type=Name.StructElem,
                S=Name.Form,
                P=self.doc,
                K=Dictionary(Type=Name.OBJR, Obj=annot, Pg=self.page.obj),
            )
        )
        self.doc.K.append(elem)
        self.nums += [key, elem]
        self.root.ParentTree.Nums = Array(self.nums)
        self.root.ParentTreeNextKey = key + 1
        return annot

    def field(
        self, name: str, rect: tuple[float, float, float, float], **keys: Any
    ) -> pikepdf.Object:
        """A text field that is its own widget."""
        keys.setdefault("FT", Name.Tx)
        annot = self.widget(rect, T=String(name), **keys)
        self.pdf.Root.AcroForm.Fields.append(annot)
        return annot

    def parent(
        self, name: str, rects: list[tuple[float, float, float, float]], **keys: Any
    ) -> tuple[pikepdf.Object, list[pikepdf.Object]]:
        """A field with one pure widget kid for each rectangle."""
        keys.setdefault("FT", Name.Tx)
        parent = self.pdf.make_indirect(Dictionary(T=String(name), Kids=Array(), **keys))
        kids = [self.widget(r, Parent=parent) for r in rects]
        parent.Kids = Array(kids)
        self.pdf.Root.AcroForm.Fields.append(parent)
        return parent, kids

    def label(self, x: float, y: float, text: str) -> str:
        return text_at(x, y, text)
