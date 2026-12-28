"""The passes, in the order they run (see docs/decisions/0005-document-passes.md)."""

from __future__ import annotations

from collections.abc import Callable

from pdfremedy.core.model import Pass
from pdfremedy.fixes.artifact_tags import ArtifactTagsPass
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass
from pdfremedy.fixes.cidset import CidSetPass
from pdfremedy.fixes.field_names import FieldNamesPass
from pdfremedy.fixes.fonts import FontsPass
from pdfremedy.fixes.form_struct import FormStructPass
from pdfremedy.fixes.heading_levels import HeadingLevelsPass
from pdfremedy.fixes.heading_sections import HeadingSectionsPass
from pdfremedy.fixes.lang import LangPass
from pdfremedy.fixes.layer_names import LayerNamesPass
from pdfremedy.fixes.link_contents import LinkContentsPass
from pdfremedy.fixes.link_struct import LinkStructPass
from pdfremedy.fixes.list_items import ListItemsPass
from pdfremedy.fixes.marked import MarkedPass
from pdfremedy.fixes.note_ids import NoteIdsPass
from pdfremedy.fixes.row_graphics import RowGraphicsPass
from pdfremedy.fixes.table_scope import TableScopePass
from pdfremedy.fixes.table_span import TableSpanPass
from pdfremedy.fixes.tabs_order import TabsOrderPass
from pdfremedy.fixes.tag_basic import TagBasicPass
from pdfremedy.fixes.title import TitlePass
from pdfremedy.fixes.unlisted import UnlistedPass

REGISTRY: dict[str, Callable[[], Pass]] = {
    LangPass.name: LangPass,
    # before title, which can take the only H1 as a title
    HeadingLevelsPass.name: HeadingLevelsPass,
    HeadingSectionsPass.name: HeadingSectionsPass,
    TitlePass.name: TitlePass,
    TagBasicPass.name: TagBasicPass,
    MarkedPass.name: MarkedPass,
    # only reports
    UnlistedPass.name: UnlistedPass,
    TabsOrderPass.name: TabsOrderPass,
    CidSetPass.name: CidSetPass,
    LayerNamesPass.name: LayerNamesPass,
    LinkContentsPass.name: LinkContentsPass,
    LinkStructPass.name: LinkStructPass,
    FormStructPass.name: FormStructPass,
    FieldNamesPass.name: FieldNamesPass,
    ListItemsPass.name: ListItemsPass,
    NoteIdsPass.name: NoteIdsPass,
    ArtifactTagsPass.name: ArtifactTagsPass,
    # before table-span, which leaves a table with something else in a row alone
    RowGraphicsPass.name: RowGraphicsPass,
    TableSpanPass.name: TableSpanPass,
    TableScopePass.name: TableScopePass,
    ArtifactsGraphicsPass.name: ArtifactsGraphicsPass,
    # last: the passes before it read the fonts of the source file as they were
    FontsPass.name: FontsPass,
}
