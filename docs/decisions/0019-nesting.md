# 0019. Two nesting faults: several /H in a section, extra content in a list item

Date: 2026-12-25. Status: accepted.

## Context

Two rules of veraPDF 1.30.4 are about where elements sit, not about what they say:

- 7.4.4-1: a node may have at most one `H` child.
- 7.2-20: an `LI` may contain only `Lbl` and `LBody`.

Both can be fixed by changing parents. Marked content, the `/ParentTree` and page content stay
as they are, because elements keep owning the same content.

## heading-sections

A document with `/H` headings is strongly structured (ISO 32000-1, 14.8.4.3.2): the level of a
heading comes from how deep its section is. In a `Document`, `Part`, `Art`, `Sect`, `Div` or the
tree root with two or more `/H` children, every one of them, with the siblings up to the next, goes
into a new `Sect` in the same place. What comes before the first heading stays.

Wrapping moves headings one level down, so the levels of two headings could change against each
other. A section before the first direct heading that holds its own `/H` is one such case, and so
is a fixed section next to an unfixed one with headings at the same depth. The pass counts the
grouping elements above every `/H` before and after, and changes nothing unless equal levels stay
equal and lower ones stay lower. It is all or nothing for a file.

It also holds the file for: numbered headings (7.4.4-2 and -3 stay), several `/H` in another kind
of element, a `/RoleMap` that redefines a standard type, another namespace, content listed
directly (MCID, MCR or OBJR) after the first heading, a sibling that needs its parent (`Caption`,
`LI`, `TR` and the like), and a tree it cannot read whole. Moving a bare MCID would change which
element the `/ParentTree` points to.

It runs before `title`, next to `heading-levels`. Neither of those reads `/H`.

## list-items

It runs after `link-struct` (and after `form-struct`, once it exists). For each `LI` that holds
some other element:

- elements right before the `LBody` go to its start, and those right after it to its end;
- with no `LBody`, one is made around them, if they are next to each other and no `Lbl` follows.

The `LI` is left alone if an element would have to cross a `Lbl` or marked content, if there are two
`LBody`, if an element is an `LI`, a table part or of an unknown type, or if the `LBody` has
`/ActualText`, `/Alt` or `/E`, which would be read instead of what moved in. Marked content listed
directly in the `LI` stays where it is: the rule does not count it. Each `LI` is decided alone.

A moved element with no `/Pg` takes its page from above. If the `LBody` names another page, the
element gets the page it had. If it had none and something in it depends on one, the `LI` is held.

## Data

The 16 corpus files that fail either rule after all other passes (2026-12-25), measured with all
passes and `--declare`:

- 7.4.4-1: all 6 pass it. They are six forms from one office, each with the form title and the
  main blocks as `/H` directly in `Document` and the smaller blocks in a `Sect`.
- 7.2-20: 9 of 10 pass it. d278143a is held: each of 3 items starts with a `Figure` (a tagged
  bullet dot) before the `Lbl`.
- No rule fails more often, apart from 5-1 showing in the 6 heading files once 7.1-8 is fixed
  (the identifier is not declared while 7.18.1-3 fails).

The pages were drawn and compared with the new trees. Things that are odd but come from the
author's tags, which the passes keep:

- In the forms, a block such as "Regulations" is now level 2, the same as the form title.
  Content that follows a small block goes on belonging to the section of the heading before it.
- da63a67b: a screenshot tagged after a nested list is now inside that list item's body.
- 0004f66a: one item has no `Lbl` and its text listed directly in the `LI`, so only its form
  fields are in the new `LBody`.

## Looked at, not done

- 7.2-10 (7 files): the extra children of a `TR` are `Span` or `Artifact` elements that hold only
  path painting (cell shading and borders), 218 of them. A certain fix is to make that marked
  content an artifact and take the empty element out. It rewrites page content, so it is its own
  change. d38fde9a also has a text box with text in one row, which has no certain place.
- 7.2-19: f123db1e has an `LBody` directly in an `L`, which needs an `LI` around it (that also
  fixes its 7.2-18). 3486b7ef ends a list with a footnote tagged `P`, which could move to right
  after the list. cf111e2f has an `L` whose two items are `P` elements, each with a nested list.
