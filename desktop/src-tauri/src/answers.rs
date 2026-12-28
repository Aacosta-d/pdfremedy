//! The answers the questions page sends (ADR 0010). The page shows text taken from untrusted
//! PDFs, so what it posts is checked here before it is written to disk.

use std::collections::HashSet;

use serde::{Deserialize, Serialize};

const MAX_BYTES: usize = 5 * 1024 * 1024;
const MAX_FILES: usize = 10_000;
const MAX_FIGURES: usize = 5_000;
const MAX_FIELDS: usize = 1_000;
const MAX_PLACES: usize = 1_000;
// the limits of the engine (core/model.py)
const MAX_ORDER_PAGES: usize = 10;
const MAX_ORDER_BLOCKS: usize = 40;

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Answers {
    pub schema_version: u32,
    pub files: Vec<FileAnswers>,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct FileAnswers {
    pub sha256: String,
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lang: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub figures: Vec<Figure>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub orders: Vec<Order>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub fields: Vec<Field>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub places: Vec<Place>,
}

/// The text one form field is read after (ADR 0017).
#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Place {
    pub id: String,
    /// The number of the text and a check of its words. `None` takes back an earlier answer.
    #[serde(deserialize_with = "Option::deserialize")]
    pub after: Option<String>,
}

fn is_place(after: &str) -> bool {
    after.split_once('-').is_some_and(|(number, check)| {
        (1..=6).contains(&number.len())
            && number.bytes().all(|b| b.is_ascii_digit())
            && (number == "0" || !number.starts_with('0'))
            && check.len() == 8
            && check
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    })
}

/// True when `places` places each field once.
fn valid_places(places: &[Place]) -> bool {
    let mut seen = HashSet::new();
    places.len() <= MAX_PLACES
        && places.iter().all(|p| {
            is_hash(&p.id) && seen.insert(&p.id) && p.after.as_deref().is_none_or(is_place)
        })
}

/// The name of one form field (ADR 0018).
#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Field {
    pub id: String,
    pub name: String,
}

/// True when `fields` names each field once, with a name that says something.
fn valid_fields(fields: &[Field]) -> bool {
    let mut seen = HashSet::new();
    fields.len() <= MAX_FIELDS
        && fields.iter().all(|f| {
            is_hash(&f.id) && seen.insert(&f.id) && !f.name.trim().is_empty() && short(&f.name, 300)
        })
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Figure {
    pub ids: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alt: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decorative: Option<bool>,
}

/// The reading order of one page (ADR 0013).
#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Order {
    pub page: u32,
    pub id: String,
    pub order: Vec<usize>,
}

/// True when `orders` answers each page once, with each block number of the page once.
fn valid_orders(orders: &[Order]) -> bool {
    let mut pages = HashSet::new();
    orders.len() <= MAX_ORDER_PAGES
        && orders.iter().all(|o| {
            let mut blocks = o.order.clone();
            blocks.sort_unstable();
            (1..=1_000_000).contains(&o.page)
                && pages.insert(o.page)
                && is_hash(&o.id)
                && (2..=MAX_ORDER_BLOCKS).contains(&blocks.len())
                && blocks.into_iter().eq(1..=o.order.len())
        })
}

fn is_hash(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn short(text: &str, limit: usize) -> bool {
    !text.is_empty() && text.chars().count() <= limit
}

impl Default for Answers {
    fn default() -> Self {
        Answers {
            schema_version: 1,
            files: Vec::new(),
        }
    }
}

impl Answers {
    pub fn parse(text: &str) -> Result<Answers, String> {
        if text.len() > MAX_BYTES {
            return Err("The answers are larger than 5 MB.".into());
        }
        let answers: Answers =
            serde_json::from_str(text).map_err(|_| "The answers could not be read.".to_string())?;
        let invalid = || Err("The answers are not valid.".to_string());
        if answers.schema_version != 1 || answers.files.len() > MAX_FILES {
            return invalid();
        }
        let mut files = HashSet::new();
        for file in &answers.files {
            let ok = is_hash(&file.sha256)
                && files.insert(&file.sha256)
                && file.name.chars().count() <= 1_000
                && file.title.as_deref().is_none_or(|t| short(t, 200))
                && file.lang.as_deref().is_none_or(|l| short(l, 100))
                && file.figures.len() <= MAX_FIGURES
                && file.figures.iter().all(|f| {
                    !f.ids.is_empty()
                        && f.ids.len() <= MAX_FIGURES
                        && f.ids.iter().all(|id| is_hash(id))
                        && match (&f.alt, f.decorative) {
                            (Some(alt), None) => short(alt, 2_000),
                            (None, Some(true)) => true,
                            _ => false,
                        }
                })
                && valid_orders(&file.orders)
                && valid_fields(&file.fields)
                && valid_places(&file.places);
            if !ok {
                return invalid();
            }
        }
        Ok(answers)
    }

    /// Puts `newer` on top of these answers: what it says wins, what it leaves out stays.
    pub fn merge(&mut self, newer: &Answers) {
        for new in &newer.files {
            let Some(old) = self.files.iter_mut().find(|f| f.sha256 == new.sha256) else {
                self.files.push(new.clone());
                continue;
            };
            old.name.clone_from(&new.name);
            old.title = new.title.clone().or(old.title.take());
            old.lang = new.lang.clone().or(old.lang.take());
            // a picture may be answered only once, so the newer answer takes its ids along
            let ids: HashSet<&String> = new.figures.iter().flat_map(|f| &f.ids).collect();
            for figure in &mut old.figures {
                figure.ids.retain(|id| !ids.contains(id));
            }
            old.figures.retain(|f| !f.ids.is_empty());
            old.figures.extend(new.figures.iter().cloned());
            old.orders
                .retain(|o| !new.orders.iter().any(|n| n.page == o.page));
            old.orders.extend(new.orders.iter().cloned());
            old.fields
                .retain(|f| !new.fields.iter().any(|n| n.id == f.id));
            old.fields.extend(new.fields.iter().cloned());
            old.places
                .retain(|p| !new.places.iter().any(|n| n.id == p.id));
            old.places
                .extend(new.places.iter().filter(|p| p.after.is_some()).cloned());
        }
    }

    /// True when everything `other` says is in these answers too. Blank text says nothing.
    pub fn covers(&self, other: &Answers) -> bool {
        let blank = |text: &Option<String>| text.as_deref().is_none_or(|t| t.trim().is_empty());
        other.files.iter().all(|file| {
            let mine = self.files.iter().find(|f| f.sha256 == file.sha256);
            (blank(&file.title) || mine.is_some_and(|m| m.title == file.title))
                && (blank(&file.lang) || mine.is_some_and(|m| m.lang == file.lang))
                && file.figures.iter().all(|new| {
                    (blank(&new.alt) && new.decorative.is_none())
                        || new.ids.iter().all(|id| {
                            mine.is_some_and(|m| {
                                m.figures.iter().any(|f| {
                                    f.ids.contains(id)
                                        && f.alt == new.alt
                                        && f.decorative == new.decorative
                                })
                            })
                        })
                })
                && file
                    .orders
                    .iter()
                    .all(|o| mine.is_some_and(|m| m.orders.contains(o)))
                && file
                    .fields
                    .iter()
                    .all(|f| mine.is_some_and(|m| m.fields.contains(f)))
                && file.places.iter().all(|p| match p.after {
                    Some(_) => mine.is_some_and(|m| m.places.contains(p)),
                    None => mine.is_none_or(|m| m.places.iter().all(|q| q.id != p.id)),
                })
        })
    }

    /// The hashes of the files that have at least one answer, or one that is taken back.
    pub fn answered(&self) -> HashSet<&str> {
        self.files
            .iter()
            .filter(|f| {
                f.title.is_some()
                    || f.lang.is_some()
                    || !f.figures.is_empty()
                    || !f.orders.is_empty()
                    || !f.fields.is_empty()
                    || !f.places.is_empty()
            })
            .map(|f| f.sha256.as_str())
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hash(c: char) -> String {
        std::iter::repeat_n(c, 64).collect()
    }

    fn parse(files: &str) -> Result<Answers, String> {
        Answers::parse(&format!(r#"{{"schema_version":1,"files":[{files}]}}"#))
    }

    #[test]
    fn the_shape_is_checked() {
        let a = hash('a');
        let ok = format!(
            r#"{{"sha256":"{a}","name":"x.pdf","title":"T","lang":"es",
                "figures":[{{"ids":["{a}"],"alt":"A cat"}},{{"ids":["{}"],"decorative":true}}]}}"#,
            hash('b')
        );
        assert!(parse(&ok).is_ok());
        for bad in [
            r#"{"sha256":"abc","name":"x"}"#.to_string(),
            format!(r#"{{"sha256":"{a}","name":"x","path":"/etc"}}"#),
            format!(r#"{{"sha256":"{a}","name":"x","title":""}}"#),
            format!(r#"{{"sha256":"{a}","name":"x","figures":[{{"ids":["{a}"]}}]}}"#),
            format!(r#"{{"sha256":"{a}","name":"x"}},{{"sha256":"{a}","name":"y"}}"#),
        ] {
            assert!(parse(&bad).is_err(), "{bad}");
        }
        assert!(Answers::parse(r#"{"schema_version":2,"files":[]}"#).is_err());
        assert!(Answers::parse("null").is_err());
        assert!(Answers::parse(&" ".repeat(MAX_BYTES + 1)).is_err());
    }

    #[test]
    fn a_confirmed_reading_order_is_an_answer() {
        let a = hash('a');
        let file = |orders: &str| format!(r#"{{"sha256":"{a}","name":"x","orders":[{orders}]}}"#);
        let order =
            |page: u32, order: &str| format!(r#"{{"page":{page},"id":"{a}","order":{order}}}"#);
        let mut all = parse(&file(&order(1, "[2,1]"))).unwrap();
        assert_eq!(all.answered().len(), 1);
        all.merge(&parse(&file(&order(2, "[1,2]"))).unwrap());
        all.merge(&parse(&file(&order(1, "[1,2]"))).unwrap());
        assert_eq!(all.files[0].orders.len(), 2);
        assert_eq!(all.files[0].orders[1].order, [1, 2]);
        for bad in [
            order(0, "[1,2]"),
            order(1, "[1]"),
            order(1, "[1,1]"),
            order(1, "[2,3]"),
            format!("{},{}", order(1, "[1,2]"), order(1, "[2,1]")),
        ] {
            assert!(parse(&file(&bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn a_field_name_is_an_answer() {
        let (a, b) = (hash('a'), hash('b'));
        let file = |fields: &str| format!(r#"{{"sha256":"{a}","name":"x","fields":[{fields}]}}"#);
        let field = |id: &str, name: &str| format!(r#"{{"id":"{id}","name":"{name}"}}"#);
        let mut all = parse(&file(&field(&a, "First name"))).unwrap();
        assert_eq!(all.answered().len(), 1);
        assert!(!Answers::default().covers(&all));
        all.merge(&parse(&file(&field(&b, "City"))).unwrap());
        all.merge(&parse(&file(&field(&a, "Family name"))).unwrap());
        assert_eq!(all.files[0].fields.len(), 2);
        assert_eq!(all.files[0].fields[1].name, "Family name");
        assert!(all.covers(&all.clone()));
        for bad in [
            field("abc", "x"),
            field(&a, " "),
            field(&a, &"x".repeat(301)),
            format!("{},{}", field(&a, "x"), field(&a, "y")),
            format!(r#"{{"id":"{a}","name":"x","page":1}}"#),
        ] {
            assert!(parse(&file(&bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn where_a_field_is_read_is_an_answer() {
        let (a, b) = (hash('a'), hash('b'));
        let file = |places: &str| format!(r#"{{"sha256":"{a}","name":"x","places":[{places}]}}"#);
        let place = |id: &str, after: &str| format!(r#"{{"id":"{id}","after":{after}}}"#);
        let mut all = parse(&file(&place(&a, r#""0-0123abcd""#))).unwrap();
        assert_eq!(all.answered().len(), 1);
        assert!(!Answers::default().covers(&all));
        all.merge(&parse(&file(&place(&b, r#""3-0123abcd""#))).unwrap());
        all.merge(&parse(&file(&place(&a, r#""7-0123abcd""#))).unwrap());
        assert_eq!(all.files[0].places.len(), 2);
        assert_eq!(all.files[0].places[1].after.as_deref(), Some("7-0123abcd"));
        assert!(all.covers(&all.clone()));
        let back = parse(&file(&place(&a, "null"))).unwrap();
        assert!(back.answered().len() == 1 && !all.covers(&back));
        all.merge(&back);
        assert!(all.covers(&back) && all.files[0].places.len() == 1);
        for bad in [
            place("abc", "null"),
            place(&a, "1"),
            place(&a, r#""01-0123abcd""#),
            place(&a, r#""1-0123ABCD""#),
            place(&a, r#""1000000-0123abcd""#),
            format!(r#"{{"id":"{a}"}}"#),
            place(&a, "true"),
            format!("{},{}", place(&a, "null"), place(&a, "null")),
            format!(r#"{{"id":"{a}","after":null,"page":1}}"#),
        ] {
            assert!(parse(&file(&bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn later_rounds_keep_earlier_answers() {
        let (a, b, f, g) = (hash('a'), hash('b'), hash('f'), hash('0'));
        let mut all = parse(&format!(
            r#"{{"sha256":"{a}","name":"x","title":"Old","figures":[{{"ids":["{f}","{g}"],"alt":"one"}}]}}"#
        ))
        .unwrap();
        let newer = parse(&format!(
            r#"{{"sha256":"{a}","name":"x","lang":"es","figures":[{{"ids":["{g}"],"decorative":true}}]}},
               {{"sha256":"{b}","name":"y","title":"New"}}"#
        ))
        .unwrap();
        all.merge(&newer);
        assert_eq!(all.files.len(), 2);
        assert_eq!(all.files[0].title.as_deref(), Some("Old"));
        assert_eq!(all.files[0].lang.as_deref(), Some("es"));
        assert_eq!(all.files[0].figures.len(), 2);
        assert_eq!(all.files[0].figures[0].ids, [f]);
        assert_eq!(all.answered().len(), 2);
        // the result is still what the engine accepts
        assert_eq!(
            Answers::parse(&serde_json::to_string(&all).unwrap()).unwrap(),
            all
        );
    }
}
