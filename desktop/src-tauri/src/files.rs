//! Which PDF files a folder holds, and where their corrected copies may go. The rule that
//! matters: a file this session did not write is never overwritten.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::UNIX_EPOCH;

use serde::Serialize;
use unicode_normalization::UnicodeNormalization;

pub const MAX_FILES: usize = 5_000;
/// Folder entries looked at in one go, so that choosing a whole disk ends.
const MAX_ENTRIES: usize = 200_000;
pub const OUTPUT_NAME: &str = "Accessible copies";

/// A PDF found in what the person chose.
#[derive(Debug, PartialEq, Eq)]
pub struct Found {
    /// Canonical path.
    pub path: PathBuf,
    /// Path inside the chosen folder, or just the name for a file chosen by itself.
    pub relative: PathBuf,
}

#[derive(Debug, Default)]
pub struct Collected {
    pub files: Vec<Found>,
    /// Canonical paths of the folders that were walked.
    pub folders: Vec<PathBuf>,
    pub duplicates: usize,
    pub not_pdf: usize,
    pub unreadable: usize,
    pub too_many: bool,
}

pub fn canonical(path: &Path) -> PathBuf {
    dunce::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
}

/// Like [`canonical`] for a path that may not exist yet.
pub fn resolve(path: &Path) -> PathBuf {
    if let Ok(found) = dunce::canonicalize(path) {
        return found;
    }
    match (path.parent(), path.file_name()) {
        (Some(parent), Some(name)) => resolve(parent).join(name),
        _ => path.to_path_buf(),
    }
}

fn is_pdf(path: &Path) -> bool {
    path.extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("pdf"))
}

/// Adds the PDFs under `chosen` to what is already listed. Symlinks inside folders are not
/// followed, `output` is not walked into, and no more than `room` files are taken. Setting
/// `stop` ends the walk at the next entry.
pub fn collect(
    chosen: &[PathBuf],
    listed: &HashSet<PathBuf>,
    output: &Path,
    room: usize,
    stop: &AtomicBool,
) -> Collected {
    let mut out = Collected::default();
    let mut seen = listed.clone();
    let output = resolve(output);
    let mut entries = 0;
    for path in chosen {
        let path = canonical(path);
        if path.is_dir() {
            out.folders.push(path.clone());
            walk(
                &path,
                &path,
                &output,
                room,
                &mut entries,
                &mut seen,
                &mut out,
                stop,
            );
        } else if is_pdf(&path) && path.is_file() {
            let name = PathBuf::from(path.file_name().unwrap_or_default());
            add(path, name, room, &mut seen, &mut out);
        } else {
            out.not_pdf += 1;
        }
    }
    out
}

fn add(
    path: PathBuf,
    relative: PathBuf,
    room: usize,
    seen: &mut HashSet<PathBuf>,
    out: &mut Collected,
) {
    // the job is JSON, so a path has to be text
    if path.to_str().is_none() {
        out.unreadable += 1;
    } else if seen.contains(&path) {
        out.duplicates += 1;
    } else if out.files.len() >= room {
        out.too_many = true;
    } else {
        seen.insert(path.clone());
        out.files.push(Found { path, relative });
    }
}

#[allow(clippy::too_many_arguments)] // the running totals of one recursion
fn walk(
    root: &Path,
    folder: &Path,
    output: &Path,
    room: usize,
    entries: &mut usize,
    seen: &mut HashSet<PathBuf>,
    out: &mut Collected,
    stop: &AtomicBool,
) {
    let Ok(read) = fs::read_dir(folder) else {
        out.unreadable += 1;
        return;
    };
    let mut children: Vec<_> = read.filter_map(Result::ok).collect();
    children.sort_by_key(|c| c.file_name());
    for child in children {
        if stop.load(Ordering::SeqCst) {
            return;
        }
        *entries += 1;
        if out.too_many || *entries > MAX_ENTRIES {
            out.too_many = true;
            return;
        }
        let path = child.path();
        // the type of the entry itself: a symlink is neither a folder nor a file here
        match child.file_type() {
            Ok(t) if t.is_dir() && path != output => {
                walk(root, &path, output, room, entries, seen, out, stop)
            }
            Ok(t) if t.is_file() && is_pdf(&path) => {
                let relative = path.strip_prefix(root).unwrap_or(&path).to_path_buf();
                add(path, relative, room, seen, out);
            }
            _ => {}
        }
    }
}

/// "Accessible copies" next to the first thing chosen. A whole drive has nothing next to it:
/// then it goes in `fallback` (the Documents folder).
pub fn default_output(first: &Path, fallback: Option<&Path>) -> PathBuf {
    let first = canonical(first);
    let beside = first.parent().or(fallback).unwrap_or(&first);
    beside.join(OUTPUT_NAME)
}

/// False when `output` is one of the chosen folders or inside one. A whole drive that was
/// added only rules out itself: otherwise there might be nowhere left to save to.
pub fn output_allowed(output: &Path, folders: &[PathBuf]) -> bool {
    let output = resolve(output);
    !folders.iter().any(|folder| {
        output == *folder || (folder.parent().is_some() && output.starts_with(folder))
    })
}

/// `wanted`, moved out of the chosen folders when it falls inside one. A folder that is
/// itself called "Accessible copies" gets its copies in "Accessible copies (2)".
pub fn outside(wanted: PathBuf, folders: &[PathBuf]) -> PathBuf {
    let mut output = wanted;
    // each step leaves one more folder, so this ends
    while let Some(folder) = folders
        .iter()
        .find(|f| !output_allowed(&output, std::slice::from_ref(f)))
    {
        let parent = folder.parent().unwrap_or(folder);
        let next = std::iter::once(OUTPUT_NAME.to_string())
            .chain((2..).map(|n| format!("{OUTPUT_NAME} ({n})")))
            .map(|name| parent.join(name))
            .find(|path| path != folder)
            .unwrap_or_else(|| parent.to_path_buf());
        if parent == folder {
            return next;
        }
        output = next;
    }
    output
}

/// What a file looked like right after this session wrote it. The engine compares it again
/// right before it replaces the file.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct Stamp {
    size: u64,
    modified_ns: u64,
}

/// The stamp of a plain file that has one name only; a link is never taken for our own file.
pub fn stamp(path: &Path) -> Option<Stamp> {
    let meta = fs::symlink_metadata(path).ok()?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() > 1 {
            return None;
        }
    }
    stamp_of(&meta)
}

fn stamp_of(meta: &fs::Metadata) -> Option<Stamp> {
    let modified = meta.modified().ok()?.duration_since(UNIX_EPOCH).ok()?;
    let modified_ns = u64::try_from(modified.as_nanos()).ok()?;
    meta.is_file().then_some(Stamp {
        size: meta.len(),
        modified_ns,
    })
}

pub type Written = HashMap<PathBuf, Stamp>;

/// Chooses output paths for one job.
pub struct Outputs<'a> {
    written: &'a Written,
    inputs: &'a HashSet<PathBuf>,
    /// Keys, because some file systems take `A.pdf` and `a.pdf` for the same file.
    taken: HashSet<String>,
}

/// NFC and lower case, as `_identity` in the engine compares names.
fn key(path: &Path) -> String {
    let composed: String = path.to_string_lossy().nfc().collect();
    composed.to_lowercase()
}

impl<'a> Outputs<'a> {
    pub fn new(written: &'a Written, inputs: &'a HashSet<PathBuf>) -> Self {
        Outputs {
            written,
            inputs,
            taken: HashSet::new(),
        }
    }

    /// Keeps a path away from the files chosen after this.
    pub fn reserve(&mut self, path: &Path) {
        self.taken.insert(key(path));
    }

    /// True when writing to `path` destroys nothing: it does not exist, or it is a file this
    /// session wrote and nothing has touched since. An input is never free.
    pub fn free(&self, path: &Path) -> bool {
        if self.taken.contains(&key(path)) || self.inputs.contains(&resolve(path)) {
            return false;
        }
        match fs::symlink_metadata(path) {
            Err(e) => e.kind() == std::io::ErrorKind::NotFound,
            Ok(_) => stamp(path).is_some_and(|now| self.written.get(path) == Some(&now)),
        }
    }

    /// `folder/relative`, or `name (2).pdf` and so on when that one is not free.
    pub fn choose(&mut self, folder: &Path, relative: &Path) -> Option<PathBuf> {
        let wanted = folder.join(relative);
        let stem = wanted.file_stem()?.to_str()?.to_string();
        let extension = wanted.extension()?.to_str()?.to_string();
        let found = std::iter::once(wanted.clone())
            .chain((2..10_000).map(|n| wanted.with_file_name(format!("{stem} ({n}).{extension}"))))
            .find(|path| self.free(path))?;
        self.reserve(&found);
        Some(found)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn touch(path: &Path, text: &str) -> PathBuf {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
        path.to_path_buf()
    }

    fn temp() -> (tempfile::TempDir, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let root = canonical(dir.path());
        (dir, root)
    }

    fn names(found: &Collected) -> Vec<String> {
        found
            .files
            .iter()
            .map(|f| f.relative.to_string_lossy().replace('\\', "/"))
            .collect()
    }

    #[test]
    fn folders_are_walked_for_pdfs() {
        let (_dir, root) = temp();
        let docs = root.join("docs");
        touch(&docs.join("a.pdf"), "a");
        touch(&docs.join("B.PDF"), "b");
        touch(&docs.join("notes.txt"), "n");
        touch(&docs.join("sub/deep/c.pdf"), "c");
        touch(&docs.join(OUTPUT_NAME).join("a.pdf"), "copy");
        let found = collect(
            std::slice::from_ref(&docs),
            &HashSet::new(),
            &docs.join(OUTPUT_NAME),
            MAX_FILES,
            &AtomicBool::new(false),
        );
        assert_eq!(names(&found), ["B.PDF", "a.pdf", "sub/deep/c.pdf"]);
        assert_eq!(found.folders, [docs]);
        assert!(!found.too_many);
    }

    #[test]
    fn duplicates_other_files_and_the_cap() {
        let (_dir, root) = temp();
        let a = touch(&root.join("d/a.pdf"), "a");
        let b = touch(&root.join("d/b.pdf"), "b");
        let text = touch(&root.join("d/t.txt"), "t");
        let listed = HashSet::from([a.clone()]);
        let found = collect(
            &[a.clone(), b.clone(), b.clone(), text],
            &listed,
            &root.join("o"),
            9,
            &AtomicBool::new(false),
        );
        assert_eq!(names(&found), ["b.pdf"]);
        assert_eq!((found.duplicates, found.not_pdf), (2, 1));
        let go = AtomicBool::new(false);
        let capped = collect(&[root.join("d")], &HashSet::new(), &root.join("o"), 1, &go);
        assert_eq!(names(&capped), ["a.pdf"]);
        assert!(capped.too_many);
    }

    #[cfg(unix)]
    #[test]
    fn symlinks_are_not_followed() {
        use std::os::unix::fs::symlink;
        let (_dir, root) = temp();
        touch(&root.join("elsewhere/x.pdf"), "x");
        touch(&root.join("docs/a.pdf"), "a");
        symlink(root.join("elsewhere"), root.join("docs/link")).unwrap();
        symlink(root.join("elsewhere/x.pdf"), root.join("docs/x.pdf")).unwrap();
        symlink(root.join("docs"), root.join("docs/loop")).unwrap();
        let go = AtomicBool::new(false);
        let found = collect(
            &[root.join("docs")],
            &HashSet::new(),
            &root.join("o"),
            9,
            &go,
        );
        assert_eq!(names(&found), ["a.pdf"]);
    }

    #[test]
    fn the_output_folder_is_next_to_the_first_choice() {
        let (_dir, root) = temp();
        let docs = root.join("docs");
        let file = touch(&docs.join("a.pdf"), "a");
        assert_eq!(default_output(&file, None), docs.join(OUTPUT_NAME));
        assert_eq!(default_output(&docs, None), root.join(OUTPUT_NAME));
        let folders = [docs.clone()];
        assert!(output_allowed(&root.join(OUTPUT_NAME), &folders));
        assert!(!output_allowed(&docs, &folders));
        assert!(!output_allowed(&docs.join("new/deeper"), &folders));
    }

    #[test]
    fn a_whole_drive_saves_to_the_documents_folder() {
        let (_dir, root) = temp();
        let drive = root.ancestors().last().unwrap().to_path_buf();
        let out = default_output(&drive, Some(&root));
        assert_eq!(out, root.join(OUTPUT_NAME));
        let folders = [drive.clone()];
        assert!(output_allowed(&out, &folders));
        assert!(!output_allowed(&drive, &folders));
        assert_eq!(outside(out.clone(), &folders), out);
    }

    #[test]
    fn a_stopped_walk_takes_nothing_more() {
        let (_dir, root) = temp();
        touch(&root.join("docs/a.pdf"), "a");
        let stop = AtomicBool::new(true);
        let found = collect(
            &[root.join("docs")],
            &HashSet::new(),
            &root.join("o"),
            9,
            &stop,
        );
        assert!(found.files.is_empty());
    }

    #[test]
    fn names_that_look_the_same_collide_and_others_do_not() {
        let (_dir, root) = temp();
        let (written, inputs) = (Written::new(), HashSet::new());
        let mut outputs = Outputs::new(&written, &inputs);
        let mut choose = |name: &str| outputs.choose(&root, Path::new(name)).unwrap();
        assert_eq!(choose("\u{e9}.pdf"), root.join("\u{e9}.pdf"));
        assert_eq!(choose("E\u{301}.pdf"), root.join("E\u{301} (2).pdf"));
        assert_eq!(choose("Stra\u{df}e.pdf"), root.join("Stra\u{df}e.pdf"));
        assert_eq!(choose("Strasse.pdf"), root.join("Strasse.pdf"));
    }

    #[test]
    fn the_default_output_moves_out_of_chosen_folders() {
        let (_dir, root) = temp();
        let docs = root.join("docs");
        let copies = docs.join(OUTPUT_NAME);
        fs::create_dir_all(&copies).unwrap();
        let out = root.join(OUTPUT_NAME);
        assert_eq!(outside(out.clone(), std::slice::from_ref(&docs)), out);
        // a later choice holds the folder the default was in
        assert_eq!(outside(copies.clone(), std::slice::from_ref(&docs)), out);
        // the chosen folder is itself the default
        let second = docs.join(format!("{OUTPUT_NAME} (2)"));
        assert_eq!(
            outside(copies.clone(), std::slice::from_ref(&copies)),
            second
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_link_into_an_input_folder_is_not_allowed() {
        let (_dir, root) = temp();
        fs::create_dir_all(root.join("docs")).unwrap();
        std::os::unix::fs::symlink(root.join("docs"), root.join("out")).unwrap();
        assert!(!output_allowed(&root.join("out"), &[root.join("docs")]));
    }

    #[test]
    fn an_existing_file_gets_a_number_and_names_do_not_collide() {
        let (_dir, root) = temp();
        touch(&root.join("out/a.pdf"), "theirs");
        touch(&root.join("out/a (2).pdf"), "theirs");
        let (written, inputs) = (Written::new(), HashSet::new());
        let mut outputs = Outputs::new(&written, &inputs);
        let out = root.join("out");
        assert_eq!(
            outputs.choose(&out, Path::new("a.pdf")).unwrap(),
            out.join("a (3).pdf")
        );
        assert_eq!(
            outputs.choose(&out, Path::new("b.pdf")).unwrap(),
            out.join("b.pdf")
        );
        assert_eq!(
            outputs.choose(&out, Path::new("B.pdf")).unwrap(),
            out.join("B (2).pdf")
        );
        assert_eq!(
            outputs.choose(&out, Path::new("sub/b.pdf")).unwrap(),
            out.join("sub/b.pdf")
        );
    }

    #[test]
    fn a_copy_of_this_session_is_replaced_until_someone_changes_it() {
        let (_dir, root) = temp();
        let copy = touch(&root.join("out/a.pdf"), "ours");
        let written = Written::from([(copy.clone(), stamp(&copy).unwrap())]);
        let inputs = HashSet::new();
        assert!(Outputs::new(&written, &inputs).free(&copy));
        fs::write(&copy, "changed by hand").unwrap();
        assert!(!Outputs::new(&written, &inputs).free(&copy));
    }

    #[test]
    fn an_input_is_never_an_output() {
        let (_dir, root) = temp();
        let input = touch(&root.join("a.pdf"), "original");
        // even if this session wrote it and the person then added the copy to the list
        let written = Written::from([(input.clone(), stamp(&input).unwrap())]);
        let inputs = HashSet::from([input.clone()]);
        let mut outputs = Outputs::new(&written, &inputs);
        assert_eq!(
            outputs.choose(&root, Path::new("a.pdf")).unwrap(),
            root.join("a (2).pdf")
        );
    }

    #[cfg(unix)]
    #[test]
    fn links_to_an_input_are_never_overwritten() {
        let (_dir, root) = temp();
        let input = touch(&root.join("in/a.pdf"), "original");
        fs::create_dir_all(root.join("out")).unwrap();
        std::os::unix::fs::symlink(&input, root.join("out/a.pdf")).unwrap();
        fs::hard_link(&input, root.join("out/b.pdf")).unwrap();
        std::os::unix::fs::symlink(root.join("gone"), root.join("out/c.pdf")).unwrap();
        let written = Written::from([(
            root.join("out/b.pdf"),
            stamp_of(&fs::metadata(&input).unwrap()).unwrap(),
        )]);
        let inputs = HashSet::from([input]);
        let outputs = Outputs::new(&written, &inputs);
        for name in ["a.pdf", "b.pdf", "c.pdf"] {
            assert!(!outputs.free(&root.join("out").join(name)), "{name}");
        }
    }
}
