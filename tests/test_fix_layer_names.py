"""The layer-names pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.layer_names import LayerNamesPass


def _pdf(properties: Any = None) -> pikepdf.Pdf:
    pdf = new_pdf()
    add_page(pdf, "q Q")
    if properties is not None:
        pdf.Root.OCProperties = properties
    return pdf


def _apply(pdf: pikepdf.Pdf, tmp_path: Path) -> PassResult:
    return LayerNamesPass().apply(pdf, Context(save(pdf, tmp_path / "in.pdf")))


def test_names_the_default_and_the_other_configurations(tmp_path: Path) -> None:
    pdf = _pdf()
    shared = pdf.make_indirect(Dictionary(Order=Array()))
    pdf.Root.OCProperties = Dictionary(
        D=shared,
        Configs=Array([shared, Dictionary(Name=String("")), Dictionary(Name=String("Print"))]),
    )
    res = _apply(pdf, tmp_path)
    props = pdf.Root.OCProperties
    assert str(props.D.Name) == "Default"
    assert [str(c.Name) for c in props.Configs] == ["Default", "Configuration 2", "Print"]
    assert [n.message for n in res.changes] == ["Named 2 layer configuration(s)."]
    assert not res.pending
    assert not _apply(pdf, tmp_path).changed


def test_existing_name_is_kept(tmp_path: Path) -> None:
    pdf = _pdf(Dictionary(D=Dictionary(Name=String("Layers of the map"))))
    assert _apply(pdf, tmp_path) == PassResult()


def test_as_is_reported_and_kept(tmp_path: Path) -> None:
    pdf = _pdf(Dictionary(D=Dictionary(AS=Array())))
    res = _apply(pdf, tmp_path)
    assert res.changed and "/AS" in pdf.Root.OCProperties.D
    assert "/AS" in res.pending[0].message


def test_name_of_the_wrong_type_is_reported_and_kept(tmp_path: Path) -> None:
    pdf = _pdf(Dictionary(D=Dictionary(Name=Name.Layers)))
    res = _apply(pdf, tmp_path)
    assert not res.changed and "not text" in res.pending[0].message
    assert pdf.Root.OCProperties.D.Name == Name.Layers


@pytest.mark.parametrize(
    "properties",
    [None, Name.x, Array(), Dictionary(), Dictionary(D=1, Configs=2), Dictionary(Configs=[3, []])],
)
def test_odd_or_absent_entries(tmp_path: Path, properties: Any) -> None:
    assert _apply(_pdf(properties), tmp_path) == PassResult()
