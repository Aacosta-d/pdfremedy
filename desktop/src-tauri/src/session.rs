//! What the app knows while it is open: the list of files, the output folder, the running
//! job and the answers. Paths live here; the screen gets ids and words.

use std::collections::HashSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, MutexGuard};
use std::thread;

use serde::Serialize;
use sha2::{Digest, Sha256};
use tauri::{AppHandle, Emitter, Manager};

use crate::answers::Answers;
use crate::engine::{self, Engine, Event, FileEvent, Job, JobFile, Outcome, Status};
use crate::files::{self, Outputs, Written};

struct Entry {
    id: String,
    input: PathBuf,
    relative: PathBuf,
    /// The copy this session wrote for this file.
    output: Option<PathBuf>,
    report: Option<PathBuf>,
    result: Option<FileEvent>,
    working: bool,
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
    lang: Option<String>,
    answers: Answers,
    pub draft: Option<Answers>,
    /// The questions page the custom protocol serves, and its number.
    page: Option<(u64, PathBuf)>,
    pages: u64,
    no_verapdf: bool,
    /// The report of the latest run that wrote one.
    last_report: Option<PathBuf>,
    closing: bool,
    temp: Option<tempfile::TempDir>,
}

pub struct Session(Mutex<State>);

impl Session {
    pub fn new() -> io::Result<Session> {
        let mut builder = tempfile::Builder::new();
        builder.prefix("pdfremedy-app-");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            builder.permissions(fs::Permissions::from_mode(0o700));
        }
        Ok(Session(Mutex::new(State {
            temp: Some(builder.tempdir()?),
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
            output_locked: self.entries.iter().any(|e| e.result.is_some()),
            job: self.job.as_ref().map(|j| JobView {
                action: j.action,
                done: j.done,
                total: j.total,
            }),
            no_verapdf: self.no_verapdf,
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

    pub fn check_output_open(&self) -> Result<(), String> {
        self.idle()?;
        if self.entries.iter().any(|e| e.result.is_some()) {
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
        self.page = None;
        self.no_verapdf = false;
        self.last_report = None;
        Ok(())
    }

    fn add(&mut self, chosen: &[PathBuf]) -> Result<Added, String> {
        self.idle()?;
        let first = chosen.first().ok_or("Nothing was chosen.")?;
        let output = self
            .output
            .clone()
            .unwrap_or_else(|| files::default_output(first));
        let listed: HashSet<_> = self.entries.iter().map(|e| e.input.clone()).collect();
        let room = files::MAX_FILES.saturating_sub(self.entries.len());
        let found = files::collect(chosen, &listed, &output, room);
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
        Ok(Added {
            notice: if left_out {
                said.clone()
            } else {
                String::new()
            },
            said,
            snapshot: self.snapshot(),
        })
    }

    pub fn cancel(&self) {
        if let Some(job) = &self.job {
            job.engine.cancel();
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
                Some(old) if outputs.free(old) => {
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
            job_files.push(JobFile {
                id: entry.id.clone(),
                input: entry.input.clone(),
                output: Some(output),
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
        if let Some(report) = &job.report {
            if let Some(stamp) = files::stamp(report) {
                self.written.insert(report.clone(), stamp);
                self.last_report = Some(report.clone());
                for entry in &mut self.entries {
                    let in_job = job.files.iter().any(|f| f.id == entry.id);
                    if in_job && entry.result.is_some() {
                        entry.report = Some(report.clone());
                    }
                }
            }
        }
        let page = job.page.as_ref()?;
        if *outcome != Outcome::Done || !page.is_file() {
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

/// Adds what a dialog or a drop gave. None when the dialog was closed.
pub fn add(app: &AppHandle, chosen: Vec<PathBuf>) -> Result<Option<Added>, String> {
    if chosen.is_empty() {
        return Ok(None);
    }
    app.state::<Session>().lock().add(&chosen).map(Some)
}

/// The bundled engine. A debug build also takes `PDFREMEDY_ENGINE`, a command line.
fn engine_command(app: &AppHandle) -> Result<Command, String> {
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
            Outcome::Done => ("done", None, None),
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
                .filter(|e| e.result.is_none())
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

/// Keeps the answers and fixes the files they are about again.
pub fn apply(app: &AppHandle, text: &str) -> Result<bool, String> {
    let newer = Answers::parse(text)?;
    let session = app.state::<Session>();
    let asking: Vec<(String, PathBuf)> = {
        let mut state = session.lock();
        state.idle()?;
        state.draft = Some(newer.clone());
        state
            .entries
            .iter()
            .filter(|e| e.result.as_ref().is_some_and(|r| r.needs_answers))
            .map(|e| (e.id.clone(), e.input.clone()))
            .collect()
    };
    // answers belong to file contents, not names; hashed without holding the lock
    let answered = newer.answered();
    let ids: Vec<String> = asking
        .into_iter()
        .filter(|(_, input)| sha256_of(input).is_ok_and(|hash| answered.contains(hash.as_str())))
        .map(|(id, _)| id)
        .collect();
    if ids.is_empty() {
        return Ok(false);
    }
    let mut state = session.lock();
    state.idle()?;
    state.answers.merge(&newer);
    let job = state.fix_job(&ids)?;
    launch(app, &mut state, job)?;
    Ok(true)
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
        session.lock().add(std::slice::from_ref(&docs)).unwrap();
        (dir, session, docs)
    }

    /// Runs a fix job through the fake engine, as `launch` does.
    fn run(state: &mut State, ids: &[&str]) -> Vec<PathBuf> {
        let ids: Vec<String> = ids.iter().map(|s| s.to_string()).collect();
        let job = state.fix_job(&ids).unwrap();
        let (engine, events) = Engine::start(crate::engine::tests::fake("normal"), &job).unwrap();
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
