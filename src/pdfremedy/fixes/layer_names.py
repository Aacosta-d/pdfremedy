"""Name the optional content (layer) configurations that have no name."""

from __future__ import annotations

from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._util import get, is_dict

MAX_CONFIGS = 10_000


class LayerNamesPass:
    """Give /Name to the layer configurations that lack one (PDF/UA-1 7.10-1).

    These are /OCProperties /D and the entries of /Configs. A name is a label for a list of
    layer settings, so a fixed neutral one says nothing that could be wrong. An /AS entry
    also fails 7.10, but removing it can change which layers are shown, so it is only
    reported.
    """

    name: ClassVar[str] = "layer-names"
    rules: ClassVar[tuple[str, ...]] = ("7.10-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        props = get(pdf.Root, "/OCProperties")
        configs: list[tuple[Any, str]] = [(get(props, "/D"), "Default")]
        others = get(props, "/Configs")
        if isinstance(others, pikepdf.Array):
            for number, config in enumerate(others, start=1):
                if number > MAX_CONFIGS:
                    break
                configs.append((config, f"Configuration {number}"))
        named = bad = automatic = 0
        seen: set[tuple[int, int]] = set()
        for config, label in configs:
            if not is_dict(config):
                continue
            if config.objgen != (0, 0):
                if config.objgen in seen:
                    continue
                seen.add(config.objgen)
            automatic += "/AS" in config
            current = get(config, "/Name")
            if current is None or (isinstance(current, pikepdf.String) and not bytes(current)):
                config["/Name"] = pikepdf.String(label)
                named += 1
            elif not isinstance(current, pikepdf.String):
                bad += 1
        changes = (Note(f"Named {named} layer configuration(s)."),) if named else ()
        pending: list[Note] = []
        if bad:
            pending.append(Note(f"{bad} layer configuration(s) have a /Name that is not text."))
        if automatic:
            pending.append(
                Note(
                    f"{automatic} layer configuration(s) switch layers automatically (/AS), "
                    "which PDF/UA-1 does not allow. Removing it could change what is shown."
                )
            )
        return PassResult(changes, tuple(pending))
