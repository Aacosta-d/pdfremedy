# 0018. Names of form fields

Date: 2026-12-25. Status: accepted.

## Problem

veraPDF rule 7.18.1-3 wants `/TU` on a form field, or `/Alt` on the structure element of its widget. 22 corpus files failed it.

## What veraPDF reads

Checked with small documents and in the code of `GFPDWidgetAnnot` and `GFPDAnnot`:

- The field of a widget is the widget itself when it has a `/T` key, even an empty one. Otherwise it is its `/Parent`. A widget with neither is not a field and needs no name.
- `/TU` is read from that one dictionary. It is not inherited from further up.
- `/Alt` is read from the element the `/ParentTree` gives for the widget, not from its ancestors.
- A widget that is hidden (flag 2) or outside the crop box needs no name.

The passes use the same rules (`fixes/_fields.py`). `/AcroForm /Fields` is not walked, because a widget's field does not depend on it.

## The pass

In 8 files every widget had a `/TU` but was only a kid of its field, so no screen reader found it. `field-names` copies the text to the field when the widgets that have one agree.

Several visible radio buttons or check boxes of one field are stricter, because the text of a button is often its answer. A group where only the first button says "Yes" would be named "Yes", the rule would pass and nobody would be asked. The text is copied only if every visible button has it and it is not an answer such as "Yes", "No" or "N/A". Otherwise a person is asked. A field repeated in several places that is not such a group still needs only the agreement of the widgets that have a text.

When the texts differ (a radio group where each button has its own text) no text names the group. Each text then goes to the `/Alt` of the button's `Form` element, only if every visible button has a text and sits alone in such an element. Nothing is written without a document language, since a `/TU` in an unknown language fails 7.2-25.

Result on the 8 files: 7.18.1-3 from 9 to 34 failed checks per file down to 0, and no other rule went up.

## A question for a person

The other fields have no text at all, so a person names them (ADR 0010). The answer is `fields: [{id, name}]`. `id` is a SHA-256 of the full field name, the type, and the page and rectangle of each widget, plus a count for fields alike in all of that.

Each question shows a cut-out of the page with the field outlined by a heavy line with a white rim, which does not depend on colour. pdfium draws the form fields too.

### Suggestions

A wrong suggestion is worse than none, because it is one click from the file. The text comes from the visible characters of the page:

- Check boxes and radio buttons: the text right after on the same line, else before it, with the lines it wraps onto. Above 160 characters, the first sentence.
- Other fields: the text before on the same line, else the line just above, else just below.
- A push button: its `/MK /CA`.
- Otherwise the field's `/T` when it reads as words and is not the start of a longer text of the page. Form tools name fields after the first words of a label.
- A field with several radio buttons or check boxes gets none from the page text. This differs from the first plan: the text beside one button names that button, not the group.

No suggestion is made when the text could belong to a neighbouring field, when captions above and below are equally near, or when the text reads as cut.

On the 10 files used to tune the rules, every suggestion was compared with the page: none named another field. One box, on two pages, gets only the first sentence of its item ("Copy of lease agreement(s)", which also asks for proof of payments). The counts on the same files are not an independent measure.

### Memory

A field can have a widget on every page. The picture comes from its first page, the suggestion from its first 3 pages. At most 3 drawn pages are in memory, and at most 200 pages are drawn for the fields of one file. Later fields are asked without a picture. A field on 600 pages took 2.2 GB when every page was kept.

## Limits

- The thresholds were chosen on those 10 files.
- A label that wraps above a text field gives no suggestion.
- The same question in several files is not shared between them.
- Nobody has used the questions with a screen reader yet.
