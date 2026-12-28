//! What the app knows while it is open: the list of files, the output folder, the running
//! job and the answers. Paths live here; the screen gets ids and words.

use std::collections::HashSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;

use serde::Serialize;
use sha2::{Digest, Sha256};
use tauri::{AppHandle, Emitter, Manager};

use crate::answers::Answers;
use crate::engine::{self, Engine, Event, FileEvent, Job, JobFile, Outcome, Status};
use crate::files::{self, Outputs, Written};
use crate::leftovers;

struct Entry {
    id: String,
    input: PathBuf,
    relative: PathBuf,
    /// The copy this session wrote for this file.
    output: Option<PathBuf>,
    report: Option<PathBuf>,
    result: Option<FileEvent>,
    working: bool,
    /// The hash of the input, known once answers were applied to it.
    sha256: Option<String>,
}

struct Running {
    engine: Engine,
    action: &'static str,
    done: usize,
    total: usize,
}

#[derive(Default)]
pub struct State {
    entries: Vec<Entry>,
    next_id: u64,
    /// The folders the person added; no copy may be written inside them.
    folders: Vec<PathBuf>,
    output: Option<PathBuf>,
    output_chosen: bool,
    written: Written,
    job: Option<Running>,
    /// True from the moment a job is being prepared until it has ended.
    busy: bool,
    /// Work done outside the lock, "look" or "apply", and how to stop it.
    preparing: Option<(&'static str, Arc<AtomicBool>)>,
    /// Where copies go when a whole drive was chosen.
    pub fallback: Option<PathBuf>,
    /// Why nothing can be fixed: a part of the app is not there.
    pub missing: Option<String>,
    lang: Option<String>,
    answers: Answers,
    pub draft: Option<Answers>,
    /// The answers that are in a copy.
    applied: Answers,
    /// True while the person is being asked about answers that would be lost.
    asking: bool,
    /// A question could not be shown: closing does not ask any more.
    cannot_ask: bool,
    /// The questions page the custom protocol serves, and its number.
    page: Option<(u64, PathBuf)>,
    pages: u64,
    no_verapdf: bool,
    /// The report of the latest run that wrote one.
    last_report: Option<PathBuf>,
    closing: bool,
    /// Held while the app lives, so that another start leaves `temp` alone. Before `temp`,
    /// because Windows cannot delete the folder while it is open.
    lock: Option<fs::File>,
    temp: Option<tempfile::TempDir>,
}

pub struct Session(Mutex<State>);

impl Session {
    pub fn new() -> io::Result<Session> {
        let mut builder = tempfile::Builder::new();
        builder.prefix(leftovers::PREFIX);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            builder.permissions(fs::Permissions::from_mode(0o700));
        }
        let temp = builder.tempdir()?;
        Ok(Session(Mutex::new(State {
            lock: leftovers::claim(temp.path()),
            temp: Some(temp),
            ..State::default()
        })))
    }

    pub fn lock(&self) -> MutexGuard<'_, State> {
        // a panic elsewhere must not leave the window without an answer
        self.0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

#[derive(Serialize, Clone)]
pub struct FileView {
    id: String,
    name: String,
    folder: String,
    /// "waiting", "working" or the engine's status.
    state: String,
    error: Option<String>,
    changed: bool,
    failed_before: Option<u64>,
    failed_after: Option<u64>,
    fixed: Vec<String>,
    left: Vec<String>,
    needs_answers: bool,
    has_copy: bool,
    /// Failed because the name was taken: the next Fix includes it.
    retry: bool,
}

#[derive(Serialize, Clone)]
pub struct JobView {
    action: &'static str,
    done: usize,
    total: usize,
}

/// Numbers what is sent to the screen, so that it can ignore an answer that arrives after
/// newer news.
fn next_seq() -> u64 {
    static SEQ: AtomicU64 = AtomicU64::new(1);
    SEQ.fetch_add(1, Ordering::SeqCst)
}

#[derive(Serialize, Clone)]
pub struct Snapshot {
    seq: u64,
    /// A file whose report is the latest one.
    report_id: Option<String>,
    files: Vec<FileView>,
    output: Option<String>,
    output_locked: bool,
    job: Option<JobView>,
    no_verapdf: bool,
    missing: Option<String>,
}

#[derive(Serialize, Clone)]
pub struct Added {
    /// Read to screen readers.
    pub said: String,
    /// Shown on the screen: empty unless something was left out.
    pub notice: String,
    pub snapshot: Snapshot,
}

#[derive(Serialize, Clone)]
struct Progress {
    seq: u64,
    action: &'static str,
    done: usize,
    total: usize,
    file: FileView,
}

#[derive(Serialize, Clone)]
struct Ended {
    action: &'static str,
    /// "done", "cancelled" or "error"
    outcome: &'static str,
    message: Option<String>,
    detail: Option<String>,
    /// Where the frame loads the questions page from.
    page: Option<String>,
    snapshot: Snapshot,
}

/// True when `draft` or `kept` holds an answer that is not in `applied`.
fn unapplied(draft: Option<&Answers>, kept: &Answers, applied: &Answers) -> bool {
    let mut all = kept.clone();
    if let Some(draft) = draft {
        all.merge(draft);
    }
    !applied.covers(&all)
}

/// What to do before answers would be thrown away.
#[derive(Debug, PartialEq, Eq)]
pub enum Step {
    /// Nothing is lost: go on.
    Go,
    /// Ask the person, then call `asked` with what they said.
    Ask,
    /// Do nothing now.
    Wait,
}

pub enum Action {
    Fix(Option<String>),
    Review,
}

const BUSY: &str = "Wait until the current step has finished.";

fn view(entry: &Entry) -> FileView {
    let result = entry.result.as_ref();
    let folder = entry.relative.parent().unwrap_or(Path::new(""));
    let state = match result {
        _ if entry.working => "working".to_string(),
        None => "waiting".to_string(),
        Some(r) => match r.status {
            Status::Passes => "passes",
            Status::Improved => "improved",
            Status::Unchanged => "unchanged",
            Status::Failed => "failed",
            Status::Unchecked | Status::Ok => "unchecked",
        }
        .to_string(),
    };
    FileView {
        id: entry.id.clone(),
        name: entry
            .relative
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned(),
        folder: folder.to_string_lossy().into_owned(),
        state,
        error: result.and_then(|r| r.error.clone()),
        changed: result.is_some_and(|r| r.changed),
        failed_before: result.and_then(|r| r.failed_before),
        failed_after: result.and_then(|r| r.failed_after),
        fixed: result.map(|r| r.fixed.clone()).unwrap_or_default(),
        left: result.map(|r| r.left.clone()).unwrap_or_default(),
        needs_answers: result.is_some_and(|r| r.needs_answers),
        has_copy: entry.output.is_some(),
        retry: result.is_some_and(|r| r.name_taken),
    }
}

fn plural(n: usize, one: &str, many: &str) -> String {
    format!("{n} {}", if n == 1 { one } else { many })
}

fn valid_lang(lang: &str) -> bool {
    let mut parts = lang.split('-');
    let primary = parts.next().unwrap_or_default();
    (2..=3).contains(&primary.len())
        && primary.bytes().all(|b| b.is_ascii_alphabetic())
        && parts.all(|p| (2..=8).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_alphanumeric()))
}

fn sha256_of(path: &Path) -> io::Result<String> {
    let mut hash = Sha256::new();
    io::copy(&mut fs::File::open(path)?, &mut hash)?;
    Ok(hash.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

impl State {
    pub fn snapshot(&self) -> Snapshot {
        Snapshot {
            seq: next_seq(),
            report_id: self
                .entries
                .iter()
                .find(|e| e.report.is_some() && e.report == self.last_report)
                .map(|e| e.id.clone()),
            files: self.entries.iter().map(view).collect(),
            output: self
                .output
                .as_ref()
                .map(|p| p.to_string_lossy().into_owned()),
            output_locked: self.output_locked(),
            job: self
                .job
                .as_ref()
                .map(|j| JobView {
                    action: j.action,
                    done: j.done,
                    total: j.total,
                })
                .or_else(|| {
                    self.preparing.as_ref().map(|(action, _)| JobView {
                        action,
                        done: 0,
                        total: 0,
                    })
                }),
            no_verapdf: self.no_verapdf,
            missing: self.missing.clone(),
        }
    }

    fn idle(&self) -> Result<(), String> {
        if self.busy {
            return Err(BUSY.into());
        }
        Ok(())
    }

    fn entry(&self, id: &str) -> Result<&Entry, String> {
        self.entries
            .iter()
            .find(|e| e.id == id)
            .ok_or_else(|| "That file is not in the list.".into())
    }

    /// Copies of one list go to one folder, unless that folder can no longer be used.
    fn output_locked(&self) -> bool {
        self.entries.iter().any(|e| e.result.is_some())
            && self
                .output
                .as_ref()
                .is_some_and(|o| files::output_allowed(o, &self.folders))
    }

    pub fn check_output_open(&self) -> Result<(), String> {
        self.idle()?;
        if self.output_locked() {
            return Err("Clear the list to save copies somewhere else.".into());
        }
        Ok(())
    }

    pub fn set_output(&mut self, folder: PathBuf) -> Result<(), String> {
        self.check_output_open()?;
        let folder = files::canonical(&folder);
        if !files::output_allowed(&folder, &self.folders) {
            return Err(
                "That folder is inside a folder you added. Choose one outside it, so that \
                 copies and originals stay apart."
                    .into(),
            );
        }
        self.output = Some(folder);
        self.output_chosen = true;
        Ok(())
    }

    fn ask(&mut self) -> Step {
        if self.asking {
            return Step::Wait;
        }
        if !unapplied(self.draft.as_ref(), &self.answers, &self.applied) {
            return Step::Go;
        }
        self.asking = true;
        Step::Ask
    }

    /// Before the list is cleared, or, with `removing`, before that file is taken out of it.
    pub fn before_discard(&mut self, removing: Option<&str>) -> Result<Step, String> {
        self.idle()?;
        let empties = removing.is_none_or(|id| {
            self.entries
                .iter()
                .all(|e| e.id == id && e.result.is_none())
        });
        Ok(if empties { self.ask() } else { Step::Go })
    }

    /// Takes what the person said: `Some(true)` to throw the answers away, None when the
    /// question could not be shown. Returns true to go on and throw them away.
    pub fn asked(&mut self, said: Option<bool>) -> bool {
        self.asking = false;
        self.cannot_ask |= said.is_none();
        said == Some(true)
    }

    /// For a request to close the window. After `Wait` and `Ask` the window stays open.
    pub fn close_requested(&mut self) -> Step {
        // once the person has agreed to close, nothing is asked again
        if !self.closing && !self.cannot_ask {
            match self.ask() {
                Step::Go => {}
                step => return step,
            }
        }
        if self.close() {
            Step::Wait
        } else {
            Step::Go
        }
    }

    pub fn remove(&mut self, id: &str) -> Result<(), String> {
        self.idle()?;
        self.entries.retain(|e| e.id != id || e.result.is_some());
        if self.entries.is_empty() {
            self.clear()?;
        }
        Ok(())
    }

    pub fn clear(&mut self) -> Result<(), String> {
        self.idle()?;
        self.entries.clear();
        self.folders.clear();
        if !self.output_chosen {
            self.output = None;
        }
        self.answers = Answers::default();
        self.draft = None;
        self.applied = Answers::default();
        self.page = None;
        self.no_verapdf = false;
        self.last_report = None;
        // a new list must not replace the copies of the one before
        self.written.clear();
        Ok(())
    }

    /// Marks the app busy with work that is done without holding the lock.
    fn prepare(&mut self, action: &'static str) -> Arc<AtomicBool> {
        let stop = Arc::new(AtomicBool::new(false));
        self.busy = true;
        self.preparing = Some((action, stop.clone()));
        stop
    }

    /// Ends that work. False when it was cancelled and its result is not wanted.
    fn prepared(&mut self, stop: &AtomicBool) -> bool {
        if stop.load(Ordering::SeqCst) {
            return false; // `cancel` has cleared the busy state already
        }
        self.preparing = None;
        self.busy = false;
        true
    }

    /// Takes into the list what a walk found.
    fn listed(&mut self, output: PathBuf, found: files::Collected) -> Added {
        let added = found.files.len();
        for file in found.files {
            self.next_id += 1;
            self.entries.push(Entry {
                id: self.next_id.to_string(),
                input: file.path,
                relative: file.relative,
                output: None,
                report: None,
                result: None,
                working: false,
                sha256: None,
            });
        }
        self.folders.extend(found.folders);
        if !self.entries.is_empty() {
            self.output = Some(output);
            // the default must not fall inside a folder added later
            if !self.output_chosen && !self.entries.iter().any(|e| e.result.is_some()) {
                self.output = self.output.take().map(|o| files::outside(o, &self.folders));
            }
        }
        let mut notice = if added > 0 {
            vec![format!("Added {}.", plural(added, "PDF", "PDFs"))]
        } else if found.duplicates > 0 {
            vec![]
        } else {
            vec!["No PDF files were found there.".to_string()]
        };
        if found.duplicates > 0 {
            notice.push(format!(
                "Already in the list: {}.",
                plural(found.duplicates, "file", "files")
            ));
        }
        if found.not_pdf > 0 {
            notice.push(format!(
                "Left out because they are not PDFs: {}.",
                found.not_pdf
            ));
        }
        if found.unreadable > 0 {
            notice.push(format!("Could not be read: {}.", found.unreadable));
        }
        if found.too_many {
            notice.push(
                "The list holds 5,000 files at most, so some were not added. Fix these first, \
                 then add the rest."
                    .into(),
            );
        }
        let said = notice.join(" ");
        let left_out =
            added == 0 || found.duplicates + found.not_pdf + found.unreadable > 0 || found.too_many;
        Added {
            notice: if left_out {
                said.clone()
            } else {
                String::new()
            },
            said,
            snapshot: self.snapshot(),
        }
    }

    pub fn cancel(&mut self) {
        if let Some(job) = &self.job {
            job.engine.cancel();
        }
        // at once, even if a folder on a network share is slow to answer
        if let Some((_, stop)) = self.preparing.take() {
            stop.store(true, Ordering::SeqCst);
            self.busy = false;
        }
    }

    /// True when the window has to stay open until the running job has stopped.
    pub fn close(&mut self) -> bool {
        self.closing = self.job.is_some();
        self.cancel();
        self.closing
    }

    pub fn delete_temp(&mut self) {
        self.page = None;
        self.lock = None;
        self.temp = None;
    }

    pub fn page(&self, path: &str) -> Option<PathBuf> {
        let (number, file) = self.page.as_ref()?;
        (path == format!("/{number}")).then(|| file.clone())
    }

    pub fn draft(&self) -> Option<Answers> {
        let mut all = self.draft.clone().unwrap_or_default();
        for file in &self.answers.files {
            if !all.files.iter().any(|f| f.sha256 == file.sha256) {
                all.files.push(file.clone());
            }
        }
        (!all.files.is_empty()).then_some(all)
    }

    pub fn copy_of(&self, id: &str) -> Result<PathBuf, String> {
        let path = self.entry(id)?.output.clone();
        path.filter(|p| files::stamp(p).is_some())
            .ok_or_else(|| "The corrected copy is not there any more.".into())
    }

    pub fn report_of(&self, id: &str) -> Result<PathBuf, String> {
        let path = self.entry(id)?.report.clone();
        path.filter(|p| files::stamp(p).is_some())
            .ok_or_else(|| "The report is not there any more.".into())
    }

    pub fn output_folder(&self) -> Result<PathBuf, String> {
        self.output
            .clone()
            .filter(|p| p.is_dir())
            .ok_or_else(|| "The folder with the copies does not exist yet.".into())
    }

    /// Writes the answers where the engine can read them. None when there are none.
    fn answers_file(&self) -> Result<Option<PathBuf>, String> {
        if self.answers.files.is_empty() {
            return Ok(None);
        }
        let path = self.temp()?.join("answers.json");
        let text = serde_json::to_vec(&self.answers).map_err(|e| e.to_string())?;
        fs::write(&path, text).map_err(|e| format!("The answers could not be saved: {e}"))?;
        Ok(Some(path))
    }

    fn temp(&self) -> Result<&Path, String> {
        self.temp
            .as_ref()
            .map(|t| t.path())
            .ok_or_else(|| "The app is closing.".into())
    }

    /// The job for `ids`: which files, and for `fix`, where their copies and the report go.
    fn fix_job(&mut self, ids: &[String]) -> Result<Job, String> {
        // before any folder is made
        if let Some(missing) = &self.missing {
            return Err(missing.clone());
        }
        let folder = self
            .output
            .clone()
            .ok_or("Choose a folder for the copies.")?;
        if !files::output_allowed(&folder, &self.folders) {
            return Err(
                "The folder for the copies is inside a folder you added. Press Change and \
                 choose another one."
                    .into(),
            );
        }
        let make = |path: &Path| {
            fs::create_dir_all(path)
                .map_err(|e| format!("A folder for the copies could not be made: {e}"))
        };
        make(&folder)?;
        let inputs: HashSet<PathBuf> = self.entries.iter().map(|e| e.input.clone()).collect();
        let mut outputs = Outputs::new(&self.written, &inputs);
        // the copies of the other files stay as they are
        for entry in self.entries.iter().filter(|e| !ids.contains(&e.id)) {
            if let Some(path) = &entry.output {
                outputs.reserve(path);
            }
        }
        let mut job_files = Vec::new();
        for entry in self.entries.iter().filter(|e| ids.contains(&e.id)) {
            let output = match &entry.output {
                Some(old) if old.starts_with(&folder) && outputs.free(old) => {
                    outputs.reserve(old);
                    old.clone()
                }
                _ => outputs
                    .choose(&folder, &entry.relative)
                    .ok_or("No free name was found for a copy.")?,
            };
            if let Some(parent) = output.parent() {
                make(parent)?;
            }
            let replace = self.written.get(&output).copied();
            job_files.push(JobFile {
                id: entry.id.clone(),
                input: entry.input.clone(),
                output: Some(output),
                replace,
            });
        }
        // every run gets a report of its own, so an earlier one is never lost
        let none = Written::new();
        let report =
            Outputs::new(&none, &inputs).choose(&folder, Path::new("pdfremedy-report.html"));
        Ok(Job {
            protocol: engine::PROTOCOL,
            action: "fix",
            files: job_files,
            lang: self.lang.clone(),
            answers: self.answers_file()?,
            report,
            page: None,
        })
    }

    fn review_job(&mut self) -> Result<Job, String> {
        let job_files: Vec<JobFile> = self
            .entries
            .iter()
            .filter(|e| e.result.as_ref().is_some_and(|r| r.needs_answers))
            .map(|e| JobFile {
                id: e.id.clone(),
                input: e.input.clone(),
                output: None,
                replace: None,
            })
            .collect();
        if job_files.is_empty() {
            return Err("There is nothing to answer.".into());
        }
        self.pages += 1;
        let page = self.temp()?.join(format!("review-{}.html", self.pages));
        Ok(Job {
            protocol: engine::PROTOCOL,
            action: "review",
            files: job_files,
            lang: self.lang.clone(),
            answers: self.answers_file()?,
            report: None,
            page: Some(page),
        })
    }

    fn on_file(&mut self, event: FileEvent, job: &Job) -> Option<FileView> {
        let running = self.job.as_mut()?;
        running.done += 1;
        let entry = self.entries.iter_mut().find(|e| e.id == event.id)?;
        entry.working = false;
        // a review says nothing about how a file was fixed
        if job.action == "fix" {
            let output = job
                .files
                .iter()
                .find(|f| f.id == event.id)?
                .output
                .as_ref()?;
            if event.status != Status::Failed {
                if let Some(stamp) = files::stamp(output) {
                    self.written.insert(output.clone(), stamp);
                    entry.output = Some(output.clone());
                }
                // the answers of this file are in its copy now
                let answered = self
                    .answers
                    .files
                    .iter()
                    .find(|f| Some(&f.sha256) == entry.sha256.as_ref());
                if let Some(file) = answered.filter(|_| !event.answers_left) {
                    self.applied.merge(&Answers {
                        files: vec![file.clone()],
                        ..Answers::default()
                    });
                    // and an answer that was taken back is no longer in it
                    let applied = self.applied.files.iter_mut();
                    for old in applied.filter(|f| f.sha256 == file.sha256) {
                        old.places.clone_from(&file.places);
                    }
                }
            } else if event.name_taken {
                // what has that name now is not ours
                self.written.remove(output);
                if entry.output.as_ref() == Some(output) {
                    entry.output = None;
                }
            }
            entry.result = Some(event);
        }
        Some(view(entry))
    }

    /// Returns where the questions page can be loaded from, after a review that worked.
    fn finish(&mut self, job: &Job, outcome: &Outcome) -> Option<String> {
        self.job = None;
        self.busy = false;
        for entry in &mut self.entries {
            entry.working = false;
        }
        // A stopped job may have replaced a copy without saying so. Nobody can tell that from an
        // edit by the person, so it is not taken for ours: the next copy gets another name.
        // only the engine knows that the file with the report's name is the one it wrote
        if let (Some(report), Outcome::Done { report: true }) = (&job.report, outcome) {
            self.last_report = Some(report.clone());
            for entry in &mut self.entries {
                let in_job = job.files.iter().any(|f| f.id == entry.id);
                if in_job && entry.result.is_some() {
                    entry.report = Some(report.clone());
                }
            }
        }
        let page = job.page.as_ref()?;
        if !matches!(outcome, Outcome::Done { .. }) || !page.is_file() {
            return None;
        }
        self.page = Some((self.pages, page.clone()));
        // Windows serves a custom protocol as a host name
        Some(if cfg!(windows) {
            format!("http://{}.localhost/{}", crate::SCHEME, self.pages)
        } else {
            format!("{}://localhost/{}", crate::SCHEME, self.pages)
        })
    }
}

impl Session {
    /// Adds what a dialog or a drop gave. The folders are walked without holding the lock, after
    /// `looking` was told so. None when it was cancelled.
    pub fn add(
        &self,
        chosen: &[PathBuf],
        looking: impl FnOnce(Snapshot),
    ) -> Result<Option<Added>, String> {
        let first = chosen.first().ok_or("Nothing was chosen.")?;
        let (stop, output, fallback, listed, room, snapshot) = {
            let mut state = self.lock();
            state.idle()?;
            let listed: HashSet<_> = state.entries.iter().map(|e| e.input.clone()).collect();
            let room = files::MAX_FILES.saturating_sub(state.entries.len());
            let stop = state.prepare("look");
            let (output, fallback) = (state.output.clone(), state.fallback.clone());
            (stop, output, fallback, listed, room, state.snapshot())
        };
        looking(snapshot);
        let output = output.unwrap_or_else(|| files::default_output(first, fallback.as_deref()));
        let found = files::collect(chosen, &listed, &output, room, &stop);
        let mut state = self.lock();
        if !state.prepared(&stop) {
            return Ok(None);
        }
        Ok(Some(state.listed(output, found)))
    }

    /// Keeps the answers and fixes the files they are about again. False when no job was
    /// started. `working` is told that the files are being read; `launch` starts the job.
    pub fn apply(
        &self,
        text: &str,
        working: impl FnOnce(Snapshot),
        launch: impl FnOnce(&mut State, Job) -> Result<(), String>,
    ) -> Result<bool, String> {
        let newer = Answers::parse(text)?;
        let (stop, asking, snapshot) = {
            let mut state = self.lock();
            state.idle()?;
            state.draft = Some(newer.clone());
            let asking: Vec<(String, PathBuf)> = state
                .entries
                .iter()
                .filter(|e| e.result.as_ref().is_some_and(|r| r.needs_answers))
                .map(|e| (e.id.clone(), e.input.clone()))
                .collect();
            (state.prepare("apply"), asking, state.snapshot())
        };
        working(snapshot);
        // answers belong to file contents, not names; hashed without holding the lock
        let answered = newer.answered();
        let hashed: Vec<(String, String)> = asking
            .into_iter()
            .filter_map(|(id, input)| {
                if stop.load(Ordering::SeqCst) {
                    return None;
                }
                let hash = sha256_of(&input).ok()?;
                answered.contains(hash.as_str()).then_some((id, hash))
            })
            .collect();
        let mut state = self.lock();
        if !state.prepared(&stop) || hashed.is_empty() {
            return Ok(false);
        }
        let mut ids = Vec::new();
        for (id, hash) in hashed {
            if let Some(entry) = state.entries.iter_mut().find(|e| e.id == id) {
                entry.sha256 = Some(hash);
            }
            ids.push(id);
        }
        let mut merged = state.answers.clone();
        merged.merge(&newer);
        let before = std::mem::replace(&mut state.answers, merged);
        let started = state.fix_job(&ids).and_then(|job| launch(&mut state, job));
        if started.is_err() {
            state.answers = before;
        }
        started.map(|()| true)
    }
}

/// Adds what a dialog or a drop gave. None when nothing was chosen or it was cancelled.
pub fn add(app: &AppHandle, chosen: Vec<PathBuf>) -> Result<Option<Added>, String> {
    if chosen.is_empty() {
        return Ok(None);
    }
    app.state::<Session>().add(&chosen, |snapshot| {
        let _ = app.emit("busy", snapshot);
    })
}

/// The bundled engine. A debug build also takes `PDFREMEDY_ENGINE`, a command line.
pub fn engine_command(app: &AppHandle) -> Result<Command, String> {
    let resources = app.path().resource_dir().map_err(|e| e.to_string())?;
    let resources = dunce::simplified(&resources);
    let from_env = std::env::var("PDFREMEDY_ENGINE")
        .ok()
        .filter(|_| cfg!(debug_assertions))
        .map(|line| engine::split_command(&line));
    let mut command = match from_env.as_deref() {
        Some([program, args @ ..]) => {
            let mut command = Command::new(program);
            command.args(args);
            command
        }
        _ => {
            let name = if cfg!(windows) {
                "pdfremedy.exe"
            } else {
                "pdfremedy"
            };
            let program = resources.join("engine").join(name);
            if !program.is_file() {
                return Err(
                    "Part of the app is missing: the engine. Install pdfremedy again.".into(),
                );
            }
            Command::new(program)
        }
    };
    command.arg("engine");
    let verapdf = resources.join("verapdf");
    if verapdf.join("verapdf-cli.jar").is_file() {
        command.env("PDFREMEDY_VERAPDF_HOME", verapdf);
    }
    Ok(command)
}

/// Starts a job on a thread of its own, which reports to the screen with events.
fn launch(app: &AppHandle, state: &mut State, job: Job) -> Result<(), String> {
    let mut command = engine_command(app)?;
    // not the folder the app was started from: the engine must not load anything from there
    command.current_dir(state.temp()?);
    let (engine, events) = Engine::start(command, &job)
        .map_err(|e| format!("The engine could not be started: {e}"))?;
    state.busy = true;
    state.job = Some(Running {
        engine: engine.clone(),
        action: job.action,
        done: 0,
        total: job.files.len(),
    });
    let app = app.clone();
    thread::spawn(move || {
        let session = app.state::<Session>();
        let outcome = engine.run(events, |event| {
            let mut state = session.lock();
            let file = match event {
                Event::Hello { verapdf, .. } => {
                    state.no_verapdf = verapdf.is_none();
                    None
                }
                Event::Start { id, .. } => {
                    state.entries.iter_mut().find(|e| e.id == id).map(|entry| {
                        entry.working = true;
                        view(entry)
                    })
                }
                Event::File(event) => state.on_file(event, &job),
                Event::Done { .. } | Event::Error { .. } => None,
            };
            let progress = file.zip(state.job.as_ref()).map(|(file, j)| Progress {
                seq: next_seq(),
                action: j.action,
                done: j.done,
                total: j.total,
                file,
            });
            drop(state);
            if let Some(progress) = progress {
                let _ = app.emit("progress", progress);
            }
        });
        let mut state = session.lock();
        let page = state.finish(&job, &outcome);
        let snapshot = state.snapshot();
        let closing = state.closing;
        drop(state);
        if closing {
            app.exit(0);
            return;
        }
        let (kind, message, detail) = match outcome {
            Outcome::Done { .. } => ("done", None, None),
            Outcome::Cancelled => ("cancelled", None, None),
            Outcome::Failed { message, detail } => ("error", Some(message), Some(detail)),
        };
        let _ = app.emit(
            "ended",
            Ended {
                action: job.action,
                outcome: kind,
                message,
                detail,
                page,
                snapshot,
            },
        );
    });
    Ok(())
}

pub fn start(app: &AppHandle, action: Action) -> Result<Snapshot, String> {
    let session = app.state::<Session>();
    let mut state = session.lock();
    state.idle()?;
    let job = match action {
        Action::Fix(lang) => {
            if lang.as_deref().is_some_and(|l| !valid_lang(l)) {
                return Err("That is not a language code.".into());
            }
            if state.entries.iter().all(|e| e.result.is_none()) {
                state.lang = lang;
            }
            let ids: Vec<String> = state
                .entries
                .iter()
                .filter(|e| e.result.as_ref().is_none_or(|r| r.name_taken))
                .map(|e| e.id.clone())
                .collect();
            if ids.is_empty() {
                return Err("There is nothing left to fix.".into());
            }
            state.fix_job(&ids)?
        }
        Action::Review => state.review_job()?,
    };
    launch(app, &mut state, job)?;
    Ok(state.snapshot())
}

pub fn apply(app: &AppHandle, answers: &str) -> Result<bool, String> {
    app.state::<Session>().apply(
        answers,
        |snapshot| {
            let _ = app.emit("busy", snapshot);
        },
        |state, job| launch(app, state, job),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn session(files: &[&str]) -> (tempfile::TempDir, Session, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let docs = files::canonical(dir.path()).join("docs");
        fs::create_dir_all(&docs).unwrap();
        for name in files {
            fs::write(docs.join(name), name).unwrap();
        }
        let session = Session::new().unwrap();
        add(&session, &docs);
        (dir, session, docs)
    }

    fn add(session: &Session, path: &Path) {
        session.add(&[path.to_path_buf()], |_| {}).unwrap().unwrap();
    }

    /// Runs a fix job through the fake engine, as `launch` does.
    fn run(state: &mut State, ids: &[&str]) -> Vec<PathBuf> {
        run_fake(state, ids, "normal")
    }

    fn run_fake(state: &mut State, ids: &[&str], mode: &str) -> Vec<PathBuf> {
        let ids: Vec<String> = ids.iter().map(|s| s.to_string()).collect();
        let job = state.fix_job(&ids).unwrap();
        let (engine, events) = Engine::start(crate::engine::tests::fake(mode), &job).unwrap();
        state.job = Some(Running {
            engine: engine.clone(),
            action: job.action,
            done: 0,
            total: job.files.len(),
        });
        let outcome = engine.run(events, |event| {
            if let Event::File(f) = event {
                state.on_file(f, &job).unwrap();
            }
        });
        state.finish(&job, &outcome);
        job.files.into_iter().map(|f| f.output.unwrap()).collect()
    }

    #[test]
    fn originals_stay_and_only_our_own_copies_are_replaced() {
        let (_dir, session, docs) = session(&["ask.pdf", "plain.pdf"]);
        let mut state = session.lock();
        let out = docs.parent().unwrap().join(files::OUTPUT_NAME);
        fs::create_dir_all(&out).unwrap();
        fs::write(out.join("plain.pdf"), "someone else's").unwrap();

        let first = run(&mut state, &["1", "2"]);
        assert_eq!(first, [out.join("ask.pdf"), out.join("plain (2).pdf")]);
        let view = state.snapshot();
        assert!(view.files[0].needs_answers && view.files[0].has_copy);
        assert_eq!(view.report_id.as_deref(), Some("1"));
        assert!(view.output_locked);

        // the second round replaces this session's copy and writes a new report
        let report = state.report_of("1").unwrap();
        assert_eq!(run(&mut state, &["1"]), [out.join("ask.pdf")]);
        assert_ne!(state.report_of("1").unwrap(), report);
        assert_eq!(state.report_of("2").unwrap(), report);

        assert_eq!(fs::read_to_string(docs.join("ask.pdf")).unwrap(), "ask.pdf");
        assert_eq!(
            fs::read_to_string(out.join("plain.pdf")).unwrap(),
            "someone else's"
        );
    }

    #[test]
    fn the_output_folder_stays_outside_the_added_folders() {
        let (_dir, session, docs) = session(&["a.pdf"]);
        let mut state = session.lock();
        assert!(state.set_output(docs.join("sub")).is_err());
        assert!(state.set_output(docs.clone()).is_err());
        assert!(state
            .set_output(docs.parent().unwrap().join("else"))
            .is_ok());
    }

    #[test]
    fn a_new_list_keeps_the_copies_of_the_one_before() {
        let (_dir, session, docs) = session(&["a.pdf"]);
        let out = docs.parent().unwrap().join(files::OUTPUT_NAME);
        assert_eq!(run(&mut session.lock(), &["1"]), [out.join("a.pdf")]);
        session.lock().clear().unwrap();
        add(&session, &docs);
        assert_eq!(run(&mut session.lock(), &["2"]), [out.join("a (2).pdf")]);
        // removing the last row clears the list too
        let mut state = session.lock();
        state.entries[0].result = None;
        state.remove("2").unwrap();
        assert!(state.written.is_empty());
    }

    #[test]
    fn a_file_that_takes_the_name_is_kept_and_another_name_is_chosen() {
        let (_dir, session, docs) = session(&["a.pdf"]);
        let out = docs.parent().unwrap().join(files::OUTPUT_NAME);
        let mut state = session.lock();
        run_fake(&mut state, &["1"], "intrude");
        let view = state.snapshot();
        assert!(view.files[0].retry && !view.files[0].has_copy);
        assert_eq!(view.files[0].state, "failed");
        assert_eq!(view.report_id, None);
        assert!(state.report_of("1").is_err());
        for name in ["a.pdf", "pdfremedy-report.html"] {
            assert_eq!(fs::read_to_string(out.join(name)).unwrap(), "theirs");
        }
        assert_eq!(run(&mut state, &["1"]), [out.join("a (2).pdf")]);
        assert!(!state.snapshot().files[0].retry);
        assert!(state.report_of("1").is_ok());
        assert_eq!(fs::read_to_string(out.join("a.pdf")).unwrap(), "theirs");
    }

    #[test]
    fn only_our_own_unchanged_copies_may_be_replaced() {
        let (_dir, session, _docs) = session(&["a.pdf"]);
        let mut state = session.lock();
        let ids = ["1".to_string()];
        assert!(state.fix_job(&ids).unwrap().files[0].replace.is_none());
        let copy = run(&mut state, &["1"]).remove(0);
        assert!(state.fix_job(&ids).unwrap().files[0].replace.is_some());
        fs::write(copy, "changed by hand").unwrap();
        assert!(state.fix_job(&ids).unwrap().files[0].replace.is_none());
    }

    #[test]
    fn a_copy_that_changed_during_a_cancelled_job_is_not_replaced() {
        let (_dir, session, _docs) = session(&["a.pdf"]);
        let mut state = session.lock();
        let copy = run(&mut state, &["1"]).remove(0);
        let job = state.fix_job(&["1".to_string()]).unwrap();
        assert!(job.files[0].replace.is_some());
        fs::write(&copy, "notes the person added meanwhile").unwrap();
        state.finish(&job, &Outcome::Cancelled);
        assert_eq!(run(&mut state, &["1"]), [copy.with_file_name("a (2).pdf")]);
        assert_eq!(
            fs::read_to_string(copy).unwrap(),
            "notes the person added meanwhile"
        );
    }

    #[test]
    fn the_folder_can_be_changed_when_it_can_no_longer_be_used() {
        let (_dir, session, docs) = session(&["a.pdf"]);
        let root = docs.parent().unwrap().to_path_buf();
        // one file first: its default folder is next to it, inside `docs`
        session.lock().clear().unwrap();
        add(&session, &docs.join("a.pdf"));
        let first = run(&mut session.lock(), &["2"]);
        assert_eq!(first, [docs.join(files::OUTPUT_NAME).join("a.pdf")]);
        fs::write(docs.join("b.pdf"), "b").unwrap();
        add(&session, &docs);
        let mut state = session.lock();
        let waiting = state.entries.last().unwrap().id.clone();
        assert!(state.fix_job(&[waiting]).is_err());
        assert!(!state.snapshot().output_locked);
        state.set_output(root.join("else")).unwrap();
        assert!(state.snapshot().output_locked);
        // the earlier copy stays; a new run for that file writes to the new folder
        assert_eq!(run(&mut state, &["2"]), [root.join("else").join("a.pdf")]);
        assert!(first[0].is_file());
    }

    #[test]
    fn folders_are_walked_without_the_lock_and_the_walk_can_be_cancelled() {
        let (_dir, session, docs) = session(&[]);
        fs::write(docs.join("a.pdf"), "a").unwrap();
        let added = session.add(std::slice::from_ref(&docs), |snapshot| {
            assert_eq!(snapshot.job.unwrap().action, "look");
            let mut state = session.0.try_lock().expect("the lock is free");
            assert!(state.clear().is_err());
            assert!(!state.close(), "the window may close at once");
            assert!(state.snapshot().job.is_none());
        });
        assert!(added.unwrap().is_none());
        assert!(session.lock().entries.is_empty());
        add(&session, &docs);
    }

    fn answers_for(path: &Path) -> String {
        format!(
            r#"{{"schema_version":1,"files":[{{"sha256":"{}","name":"ask.pdf","title":"T"}}]}}"#,
            sha256_of(path).unwrap()
        )
    }

    #[test]
    fn applying_answers_keeps_the_app_busy() {
        let (_dir, session, docs) = session(&["ask.pdf"]);
        run(&mut session.lock(), &["1"]);
        let text = answers_for(&docs.join("ask.pdf"));
        let busy = |snapshot: Snapshot| {
            assert_eq!(snapshot.job.unwrap().action, "apply");
            assert!(session.lock().clear().is_err());
        };
        // a job that does not start leaves the answers as they were
        let failed = session.apply(&text, busy, |_, _| Err("no engine".into()));
        assert!(failed.is_err());
        assert!(session.lock().answers.files.is_empty());
        session.lock().idle().unwrap();
        let cancelled = session.apply(
            &text,
            |_| session.lock().cancel(),
            |_, _| panic!("nothing may start"),
        );
        assert_eq!(cancelled, Ok(false));
        session.lock().idle().unwrap();
        let started = session.apply(&text, busy, |_, job| {
            assert_eq!(job.files.len(), 1);
            Ok(())
        });
        assert_eq!(started, Ok(true));
        assert_eq!(session.lock().answers.files.len(), 1);
    }

    #[test]
    fn only_answers_that_are_in_no_copy_count() {
        let hash = "a".repeat(64);
        let answers = |fields: &str| {
            Answers::parse(&format!(
                r#"{{"schema_version":1,"files":[{{"sha256":"{hash}","name":"x"{fields}}}]}}"#
            ))
            .unwrap()
        };
        let none = Answers::default();
        let title = answers(r#","title":"T""#);
        let alt = |text: &str| {
            answers(&format!(
                r#","figures":[{{"ids":["{hash}"],"alt":"{text}"}}]"#
            ))
        };
        let order = answers(&format!(
            r#","orders":[{{"page":1,"id":"{hash}","order":[2,1]}}]"#
        ));
        assert!(!unapplied(None, &none, &none));
        // no real content
        for draft in [
            &none,
            &answers(""),
            &answers(r#","title":"  ""#),
            &alt("  "),
        ] {
            assert!(!unapplied(Some(draft), &none, &none), "{draft:?}");
        }
        for draft in [&title, &alt("A cat"), &order] {
            assert!(unapplied(Some(draft), &none, &none), "{draft:?}");
            // it only repeats what was applied
            assert!(!unapplied(Some(draft), draft, draft), "{draft:?}");
            // kept for a job that did not write the copy
            assert!(unapplied(None, draft, &none), "{draft:?}");
        }
        // changed after it was applied
        assert!(unapplied(Some(&alt("A dog")), &alt("A cat"), &alt("A cat")));
        // another file's answer is not this one's
        let mut other = title.clone();
        other.files[0].sha256 = "b".repeat(64);
        assert!(unapplied(Some(&other), &title, &title));
    }

    #[test]
    fn answers_are_applied_when_their_copy_is_written() {
        let (_dir, session, docs) = session(&["ask.pdf"]);
        run(&mut session.lock(), &["1"]);
        let text = answers_for(&docs.join("ask.pdf"));
        session.lock().draft = Some(Answers::parse(&text).unwrap());
        assert_eq!(session.lock().before_discard(None), Ok(Step::Ask));
        session.lock().asked(Some(false));
        let mut job = None;
        session
            .apply(
                &text,
                |_| {},
                |_, started| {
                    job = Some(started);
                    Ok(())
                },
            )
            .unwrap();
        let mut state = session.lock();
        // a job that was stopped before the file left them out of the copy
        state.finish(&job.unwrap(), &Outcome::Cancelled);
        assert_eq!(state.close_requested(), Step::Ask);
        state.asked(Some(false));
        run(&mut state, &["1"]);
        assert_eq!(state.before_discard(None), Ok(Step::Go));
        assert_eq!(state.close_requested(), Step::Go);
    }

    #[test]
    fn an_answer_that_is_taken_back_leaves_the_copy() {
        let (_dir, session, docs) = session(&["ask.pdf"]);
        run(&mut session.lock(), &["1"]);
        let hash = sha256_of(&docs.join("ask.pdf")).unwrap();
        let text = |after: &str| {
            format!(
                r#"{{"schema_version":1,"files":[{{"sha256":"{hash}","name":"x","places":[{{"id":"{hash}","after":{after}}}]}}]}}"#
            )
        };
        for (after, kept) in [(r#""1-0123abcd""#, 1), ("null", 0)] {
            let started = session.apply(&text(after), |_| {}, |_, _| Ok(()));
            assert_eq!(started, Ok(true));
            let mut state = session.lock();
            run(&mut state, &["1"]);
            assert_eq!(state.answers.files[0].places.len(), kept);
            assert_eq!(state.applied.files[0].places.len(), kept);
            // the file still has another question
            state.entries[0].result.as_mut().unwrap().needs_answers = true;
        }
    }

    #[test]
    fn an_answer_the_engine_could_not_write_is_not_applied() {
        let (_dir, session, docs) = session(&["ask.pdf"]);
        let mut state = session.lock();
        run(&mut state, &["1"]);
        let text = answers_for(&docs.join("ask.pdf"));
        state.answers = Answers::parse(&text).unwrap();
        state.entries[0].sha256 = Some(state.answers.files[0].sha256.clone());
        let ids = ["1".to_string()];
        for (left, step) in [(true, Step::Ask), (false, Step::Go)] {
            let job = state.fix_job(&ids).unwrap();
            let (engine, _events) =
                Engine::start(crate::engine::tests::fake("normal"), &job).unwrap();
            state.job = Some(Running {
                engine,
                action: job.action,
                done: 0,
                total: 1,
            });
            let mut event = state.entries[0].result.clone().unwrap();
            event.answers_left = left;
            state.on_file(event, &job).unwrap();
            state.finish(&job, &Outcome::Cancelled);
            assert_eq!(state.before_discard(None), Ok(step));
            state.asked(Some(false));
        }
    }

    #[test]
    fn one_question_at_a_time_and_the_window_can_always_be_closed() {
        let (_dir, session, docs) = session(&["ask.pdf"]);
        let mut state = session.lock();
        // nothing typed
        assert_eq!(state.before_discard(None), Ok(Step::Go));
        assert_eq!(state.close_requested(), Step::Go);
        run(&mut state, &["1"]);
        state.draft = Some(Answers::parse(&answers_for(&docs.join("ask.pdf"))).unwrap());
        // a file with a result stays, so removing it loses nothing
        assert_eq!(state.before_discard(Some("1")), Ok(Step::Go));
        assert_eq!(state.close_requested(), Step::Ask);
        assert_eq!(state.close_requested(), Step::Wait);
        assert_eq!(state.before_discard(None), Ok(Step::Wait));
        assert!(!state.asked(Some(false)));
        assert_eq!(state.close_requested(), Step::Ask);
        assert!(state.asked(Some(true)));
        // the question could not be shown: nothing is thrown away, and closing works
        assert_eq!(state.before_discard(None), Ok(Step::Ask));
        assert!(!state.asked(None));
        assert_eq!(state.close_requested(), Step::Go);
        assert!(state.draft.is_some());
    }

    #[test]
    fn the_temp_folder_is_locked_until_the_app_ends() {
        let session = Session::new().unwrap();
        let mut state = session.lock();
        let folder = state.temp().unwrap().to_path_buf();
        let other = fs::File::open(folder.join("lock")).unwrap();
        assert!(other.try_lock().is_err());
        state.delete_temp();
        assert!(!folder.exists());
        assert!(other.try_lock().is_ok());
    }

    #[test]
    fn a_missing_engine_leaves_no_folder_behind() {
        let (_dir, session, docs) = session(&["a.pdf"]);
        let mut state = session.lock();
        state.missing = Some("Part of the app is missing: the engine.".into());
        assert!(state.fix_job(&["1".to_string()]).is_err());
        assert!(!docs.parent().unwrap().join(files::OUTPUT_NAME).exists());
    }

    #[test]
    fn the_page_is_served_only_under_its_number() {
        let mut state = State {
            page: Some((2, PathBuf::from("/x/review-2.html"))),
            ..State::default()
        };
        assert!(state.page("/2").is_some());
        for path in ["/1", "/", "/2/../3", "/review-2.html"] {
            assert!(state.page(path).is_none(), "{path}");
        }
        state.delete_temp();
        assert!(state.page("/2").is_none());
    }

    #[test]
    fn language_codes_and_hashes() {
        assert!(valid_lang("en") && valid_lang("es-MX") && valid_lang("zh-Hant-TW"));
        assert!(!valid_lang("") && !valid_lang("english") && !valid_lang("en_US"));
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("a");
        fs::write(&file, "abc").unwrap();
        assert!(sha256_of(&file).unwrap().starts_with("ba7816bf8f01cfea"));
    }
}
