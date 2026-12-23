"""The second language rule, for lists, calendars and directories. All samples are our own."""

from __future__ import annotations

import pytest

from pdfremedy.fixes import _langdetect

DATES = ["3", "7", "12", "18", "21", "26"]


def _calendar(days: str, months: str, events: str, lines: int = 36) -> str:
    d, m, e = days.split(), months.split(), events.split("|")
    return "\n".join(
        f"{d[i % len(d)]} {m[i % len(m)]} {DATES[i % len(DATES)]} {e[i % len(e)]}"
        for i in range(lines)
    )


EN_CALENDAR = _calendar(
    "Monday Tuesday Wednesday Thursday Friday",
    "January March June September October December",
    "Autumn term begins|Teaching ends|Library closed for the holiday|Examinations start"
    "|Results are posted|Last day to withdraw|Staff training day",
)

ES_CALENDAR = _calendar(
    "lunes martes miércoles jueves viernes",
    "enero marzo mayo junio septiembre octubre",
    "Inicio de clases|Fin de clases|Día festivo|Exámenes finales|Entrega de notas",
)

OTHER_CALENDARS = {
    "fr": (
        "lundi mardi mercredi jeudi vendredi",
        "janvier mars mai juin septembre octobre",
        "Début des cours|Fin des cours|Jour férié|Examens finaux|Remise des notes",
    ),
    "de": (
        "Montag Dienstag Mittwoch Donnerstag Freitag",
        "Januar März Mai Juni September Oktober",
        "Beginn der Vorlesungen|Ende der Vorlesungen|Feiertag|Prüfungen|Noten fällig",
    ),
    "pt": (
        "segunda terça quarta quinta sexta",
        "janeiro março maio junho setembro outubro",
        "Início das aulas|Fim das aulas|Feriado|Exames finais|Entrega de notas",
    ),
    "it": (
        "lunedì martedì mercoledì giovedì venerdì",
        "gennaio marzo maggio giugno settembre ottobre",
        "Inizio delle lezioni|Fine delle lezioni|Festa|Esami finali|Consegna dei voti",
    ),
    "nl": (
        "maandag dinsdag woensdag donderdag vrijdag",
        "januari maart mei juni september oktober",
        "Begin van de lessen|Einde van de lessen|Feestdag|Examens|Cijfers bekend",
    ),
    "ca": (
        "dilluns dimarts dimecres dijous divendres",
        "gener març maig juny setembre octubre",
        "Inici de les classes|Final de les classes|Dia festiu|Exàmens finals|Lliurament de notes",
    ),
    "gl": (
        "luns martes mércores xoves venres",
        "xaneiro marzo maio xuño setembro outubro",
        "Inicio das clases|Fin das clases|Día festivo|Exames finais|Entrega das notas",
    ),
}


def _names(names: str, lines: int = 40) -> str:
    n = names.split()
    return "\n".join(
        f"{n[i % len(n)]} {n[(i * 7 + 3) % len(n)]} Room {100 + i}" for i in range(lines)
    )


NAMES_UNDER_ENGLISH_HEADINGS = [
    "Staff directory of the department. These are the people who are with us this year.\n"
    + _names(names)
    for names in (
        "Zhang Wang Li Zhao Chen Yang Huang Wu Xiaoming Jianguo Meiling Zhiqiang",
        "Kowalski Nowak Wójcik Kamiński Katarzyna Grzegorz Agnieszka Paweł Zieliński",
        "García Rodríguez Fernández López Sánchez Guadalupe Ximena Muñoz Álvarez",
        "Virtanen Korhonen Mäkinen Nieminen Hämäläinen Aino Eero Juhani Väinö",
    )
]

CODES = "\n".join(
    f"MATH {100 + i} MWF 9:00 am SKU-{i * 7919:06d} qty {i % 9} USD {i * 3}.00" for i in range(60)
)
SOURCE = "\n".join(
    f"def f{i}(x, y=None): return [x[{i}] for x in y if x is not None] or {{'k{i}': x}}"
    for i in range(30)
)
JUNK = " ".join(f"{'qzxvkj'[i % 6 :]}{'wrtpl'[: i % 5]} xq" for i in range(200))


def _without_second_rule(text: str, monkeypatch: pytest.MonkeyPatch) -> str | None:
    with monkeypatch.context() as m:
        m.setattr(_langdetect, "_confirmed_by_words", lambda *args: False)
        return _langdetect.detect_text(text).lang


def test_english_calendar_needs_the_second_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _without_second_rule(EN_CALENDAR, monkeypatch) is None
    assert _langdetect.detect_text(EN_CALENDAR).lang == "en"


def test_spanish_calendar_is_spanish() -> None:
    assert _langdetect.detect_text(ES_CALENDAR).lang == "es"


class _Unsure:
    """A classifier that always says the same language, never confidently enough for rule one."""

    def __init__(self, lang: str) -> None:
        self.lang = lang

    def classify(self, text: str) -> tuple[str, float]:
        return self.lang, 0.7


@pytest.mark.parametrize(("text", "lang"), [(EN_CALENDAR, "en"), (ES_CALENDAR, "es")])
def test_words_confirm_an_unsure_classifier(text: str, lang: str) -> None:
    assert _langdetect.detect_text(text, _Unsure(lang)).lang == lang


@pytest.mark.parametrize("language", sorted(OTHER_CALENDARS))
@pytest.mark.parametrize("claimed", ["en", "es"])
def test_words_veto_a_classifier_that_is_wrong(language: str, claimed: str) -> None:
    text = _calendar(*OTHER_CALENDARS[language])
    assert _langdetect.detect_text(text, _Unsure(claimed)).lang is None


@pytest.mark.parametrize("language", sorted(OTHER_CALENDARS))
def test_other_calendars_are_never_english_or_spanish(language: str) -> None:
    assert _langdetect.detect_text(_calendar(*OTHER_CALENDARS[language])).lang in (language, None)


@pytest.mark.parametrize("english_in_ten", [3, 5, 7])
def test_interleaved_english_and_spanish_is_not_confirmed(english_in_ten: int) -> None:
    lines = [
        (EN_CALENDAR if i % 10 < english_in_ten else ES_CALENDAR).splitlines()[i % 36]
        for i in range(60)
    ]
    for claimed in ("en", "es"):
        assert _langdetect.detect_text("\n".join(lines), _Unsure(claimed)).lang is None


@pytest.mark.parametrize("text", NAMES_UNDER_ENGLISH_HEADINGS)
def test_an_english_heading_does_not_speak_for_a_list_of_names(text: str) -> None:
    assert _langdetect.detect_text(text, _Unsure("en")).lang is None


@pytest.mark.parametrize("text", [CODES, SOURCE, JUNK], ids=["codes", "source", "junk"])
def test_text_that_is_not_prose_is_not_confirmed(text: str) -> None:
    assert _langdetect.detect_text(text, _Unsure("en")).lang is None


class _Says:
    """A classifier that always gives the same answer."""

    def __init__(self, lang: str, prob: float) -> None:
        self.answer = (lang, prob)

    def classify(self, text: str) -> tuple[str, float]:
        return self.answer


POLISH = (
    "Studenci powinni zapisać się na zajęcia przed końcem miesiąca, ponieważ liczba miejsc "
    "jest ograniczona i nie będzie dodatkowych terminów. "
) * 8


def test_pidgin_is_never_written() -> None:
    assert _langdetect.detect_text(POLISH, _Says("pcm", 1.0)).lang is None


def test_a_list_of_names_gets_no_language_but_prose_does() -> None:
    names = "Kowalski Nguyen Yilmaz Wojcik Tran Demir Nowak Pham Kaya Zielinski " * 12
    assert _langdetect.detect_text(names, _Says("pl", 1.0)).lang is None
    directory = "Kowalski, Jan jan.kowalski@lincoln.k12.us\n" * 80
    assert _langdetect.detect_text(directory, _Says("pl", 1.0)).lang is None
    assert _langdetect.detect_text(POLISH, _Says("pl", 1.0)).lang == "pl"


def test_a_script_without_case_is_not_taken_for_names() -> None:
    assert (
        _langdetect.detect_text("学生は月末までに登録してください。 " * 60, _Says("ja", 1.0)).lang
        == "ja"
    )


@pytest.mark.parametrize(
    "lines",
    [
        ("Them nqi kawm ntawv", "Hnub pib kawm ntawv", "Lub rooj sib tham rau cov tub ntxhais"),
        ("Peye frè lekòl la", "Premye jou klas yo", "Enskripsyon pou nouvo elèv yo"),
    ],
)
def test_a_language_common_in_schools_mixed_with_english_is_not_english(
    lines: tuple[str, ...],
) -> None:
    english = (
        "Monday May 3 classes begin",
        "Registration for all students",
        "The office is closed",
    )
    text = "\n".join(f"{lines[i % 3]}\n{english[i % 3]}" for i in range(40))
    assert _langdetect.detect_text(text, _Says("en", 0.7)).lang is None


def test_words_shared_with_english_or_spanish_are_not_foreign() -> None:
    assert not {"per", "met", "mars", "con"} & _langdetect._FOREIGN["en"]
    assert not {"si", "le", "les", "dos"} & _langdetect._FOREIGN["es"]
