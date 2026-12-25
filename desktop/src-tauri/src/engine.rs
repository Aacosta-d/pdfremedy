//! Runs `pdfremedy engine` for one job, following docs/decisions/0012-desktop-app.md: one line
//! of JSON goes in, one JSON object per line comes out, and closing standard input cancels.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::files::Stamp;

pub const PROTOCOL: u32 = 1;
const MAX_LINE: u64 = 4 * 1024 * 1024;
const STDERR_KEPT: usize = 8 * 1024;
const GRACE: Duration = Duration::from_secs(5);

#[derive(Serialize)]
pub struct Job {
    pub protocol: u32,
    pub action: &'static str,
    pub files: Vec<JobFile>,
    pub lang: Option<String>,
    pub answers: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub report: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub page: Option<PathBuf>,
}

#[derive(Serialize)]
pub struct JobFile {
    pub id: String,
    pub input: PathBuf,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output: Option<PathBuf>,
    /// The copy this session wrote at `output`; without it, or when the file there is not that
    /// one any more, the engine replaces nothing.
    pub replace: Option<Stamp>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Passes,
    Improved,
    Unchanged,
    Unchecked,
    Failed,
    /// What a `review` job says about a file it could read.
    Ok,
}

#[derive(Debug, Clone, Deserialize)]
pub struct FileEvent {
    pub id: String,
    pub status: Status,
    #[serde(default)]
    pub changed: bool,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub failed_before: Option<u64>,
    #[serde(default)]
    pub failed_after: Option<u64>,
    #[serde(default)]
    pub fixed: Vec<String>,
    #[serde(default)]
    pub left: Vec<String>,
    #[serde(default)]
    pub needs_answers: bool,
    /// Failed because someone else's file has the output's name now.
    #[serde(default)]
    pub name_taken: bool,
    /// Something the person answered is not in the copy.
    #[serde(default)]
    pub answers_left: bool,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "event", rename_all = "lowercase")]
pub enum Event {
    Hello {
        protocol: u32,
        #[serde(default)]
        verapdf: Option<String>,
    },
    Start {
        id: String,
    },
    File(FileEvent),
    Done {
        #[serde(default)]
        cancelled: bool,
        /// The job's report was written.
        #[serde(default)]
        report: bool,
    },
    Error {
        message: String,
    },
}

/// How a job ended.
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    Done {
        report: bool,
    },
    Cancelled,
    /// `detail` is the end of what the engine wrote to standard error.
    Failed {
        message: String,
        detail: String,
    },
}

/// Splits a command line into the program and its arguments. Quotes group words; backslashes
/// are ordinary characters, so Windows paths work.
pub fn split_command(line: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut current = String::new();
    let mut quote = None;
    let mut started = false;
    for c in line.chars() {
        match quote {
            Some(q) if c == q => quote = None,
            Some(_) => current.push(c),
            None if c == '"' || c == '\'' => {
                quote = Some(c);
                started = true;
            }
            None if c.is_whitespace() => {
                if started {
                    parts.push(std::mem::take(&mut current));
                    started = false;
                }
            }
            None => {
                current.push(c);
                started = true;
            }
        }
    }
    if started {
        parts.push(current);
    }
    parts
}

/// A running engine. Cheap to clone; `cancel` works from any thread.
#[derive(Clone)]
pub struct Engine {
    child: Arc<Mutex<Child>>,
    stdin: Arc<Mutex<Option<ChildStdin>>>,
    stderr: Arc<Mutex<VecDeque<u8>>>,
    cancelled: Arc<AtomicBool>,
    /// Holds the engine and everything it starts; closing it kills them all.
    #[cfg(windows)]
    tree: Arc<Mutex<Option<tree::Tree>>>,
}

pub struct Events {
    lines: mpsc::Receiver<Vec<u8>>,
    stderr_done: mpsc::Receiver<()>,
}

impl Engine {
    pub fn start(mut command: Command, job: &Job) -> Result<(Engine, Events), String> {
        let mut line = serde_json::to_vec(job).map_err(|e| e.to_string())?;
        line.push(b'\n');
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8");
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            // its own group, so that killing it also stops the Java it started
            command.process_group(0);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = command.spawn().map_err(|e| e.to_string())?;
        // before the job line is written, so that the engine has started nothing yet
        #[cfg(windows)]
        let tree = Arc::new(Mutex::new(tree::Tree::of(&child)));
        let stdin = child.stdin.take().expect("stdin is piped");
        let stdout = child.stdout.take().expect("stdout is piped");
        let mut stderr_pipe = child.stderr.take().expect("stderr is piped");

        let stderr = Arc::new(Mutex::new(VecDeque::new()));
        let (stderr_tx, stderr_done) = mpsc::channel();
        let kept = stderr.clone();
        thread::spawn(move || {
            let mut chunk = [0; 4096];
            while let Ok(n @ 1..) = stderr_pipe.read(&mut chunk) {
                let mut kept = kept.lock().unwrap();
                kept.extend(&chunk[..n]);
                let extra = kept.len().saturating_sub(STDERR_KEPT);
                kept.drain(..extra);
            }
            let _ = stderr_tx.send(());
        });

        let (tx, lines) = mpsc::channel();
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            loop {
                let mut line = Vec::new();
                match (&mut reader).take(MAX_LINE).read_until(b'\n', &mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        if tx.send(line).is_err() {
                            break;
                        }
                    }
                }
            }
        });

        let engine = Engine {
            child: Arc::new(Mutex::new(child)),
            stdin: Arc::new(Mutex::new(None)),
            stderr,
            cancelled: Arc::new(AtomicBool::new(false)),
            #[cfg(windows)]
            tree,
        };
        // written on a thread of its own: a long job must not block if the engine is slow to read
        let writer = engine.clone();
        thread::spawn(move || {
            let mut stdin = stdin;
            if stdin.write_all(&line).and_then(|()| stdin.flush()).is_ok() {
                let mut slot = writer.stdin.lock().unwrap();
                if !writer.cancelled.load(Ordering::SeqCst) {
                    *slot = Some(stdin); // stays open until the job ends or is cancelled
                }
            }
        });
        Ok((engine, Events { lines, stderr_done }))
    }

    /// Closes standard input, then kills the engine if it has not stopped within 5 seconds.
    pub fn cancel(&self) {
        {
            let mut slot = self.stdin.lock().unwrap();
            if self.cancelled.swap(true, Ordering::SeqCst) {
                return;
            }
            slot.take();
        }
        let engine = self.clone();
        thread::spawn(move || engine.stop_within(GRACE));
    }

    /// Kills the engine's workers and Java, which can outlive an engine that died.
    fn kill_tree(&self, _child: &Child) {
        #[cfg(unix)]
        // SAFETY: an id is not reused while its group still has members
        unsafe {
            libc::killpg(_child.id() as libc::pid_t, libc::SIGKILL);
        }
        #[cfg(windows)]
        self.tree.lock().unwrap().take();
    }

    /// Waits for the engine to exit, and kills it after `grace`. Nothing it started is left.
    fn stop_within(&self, grace: Duration) {
        let deadline = Instant::now() + grace;
        loop {
            let mut child = self.child.lock().unwrap();
            match child.try_wait() {
                Ok(Some(_)) => return self.kill_tree(&child),
                Err(_) => return,
                Ok(None) if Instant::now() >= deadline => {
                    self.kill_tree(&child);
                    let _ = child.kill();
                    let _ = child.wait();
                    return;
                }
                Ok(None) => {}
            }
            drop(child);
            thread::sleep(Duration::from_millis(50));
        }
    }

    fn exited(&self) -> bool {
        !matches!(self.child.lock().unwrap().try_wait(), Ok(None))
    }

    /// Reads events until the job ends, passing each one to `on_event`.
    pub fn run(&self, events: Events, mut on_event: impl FnMut(Event)) -> Outcome {
        let mut done = None;
        let mut report = false;
        let mut error = None;
        let mut exit_seen: Option<Instant> = None;
        while done.is_none() && error.is_none() {
            match events.lines.recv_timeout(Duration::from_millis(100)) {
                Ok(line) => match serde_json::from_slice::<Event>(&line) {
                    Ok(Event::Hello { protocol, .. }) if protocol != PROTOCOL => {
                        error = Some("The engine does not match this app.".to_string());
                    }
                    Ok(Event::Done {
                        cancelled,
                        report: written,
                    }) => (done, report) = (Some(cancelled), written),
                    Ok(Event::Error { message }) => error = Some(message),
                    Ok(event) => on_event(event),
                    Err(_) => {} // not an event this version knows
                },
                Err(RecvTimeoutError::Disconnected) => break,
                Err(RecvTimeoutError::Timeout) => {
                    // a child of the engine can keep the pipe open after the engine is gone
                    if exit_seen.is_none() && self.exited() {
                        exit_seen = Some(Instant::now());
                    }
                    if exit_seen.is_some_and(|t| t.elapsed() > Duration::from_secs(1)) {
                        break;
                    }
                }
            }
        }
        self.stdin.lock().unwrap().take();
        self.stop_within(GRACE);
        let cancelled = self.cancelled.load(Ordering::SeqCst);
        match (done, error) {
            (Some(true), _) => Outcome::Cancelled,
            (Some(false), _) => Outcome::Done { report },
            _ if cancelled => Outcome::Cancelled,
            (None, message) => {
                let _ = events.stderr_done.recv_timeout(Duration::from_secs(1));
                let kept: Vec<u8> = self.stderr.lock().unwrap().iter().copied().collect();
                Outcome::Failed {
                    message: message
                        .unwrap_or_else(|| "The engine stopped before it finished.".to_string()),
                    detail: String::from_utf8_lossy(&kept).trim().to_string(),
                }
            }
        }
    }
}

/// A Windows job object with "kill on close". The app dying closes it too.
#[cfg(windows)]
mod tree {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    pub struct Tree(HANDLE);

    // SAFETY: a job handle may be used from any thread
    unsafe impl Send for Tree {}

    impl Tree {
        /// None if Windows refuses; the engine itself is still killed when it has to be.
        pub fn of(child: &Child) -> Option<Tree> {
            // SAFETY: no attributes and no name; the handle is closed by `Drop`
            let job = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if job.is_null() {
                return None;
            }
            let tree = Tree(job);
            // SAFETY: a plain structure of numbers, for which zero is valid
            let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            // SAFETY: the pointer and the size describe `limits`; both handles are open
            let done = unsafe {
                SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    std::ptr::from_ref(&limits).cast(),
                    std::mem::size_of_val(&limits) as u32,
                ) != 0
                    && AssignProcessToJobObject(job, child.as_raw_handle() as HANDLE) != 0
            };
            done.then_some(tree)
        }
    }

    impl Drop for Tree {
        fn drop(&mut self) {
            // SAFETY: the handle is ours and open
            unsafe { CloseHandle(self.0) };
        }
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use std::fs;
    use std::path::Path;

    pub fn fake(mode: &str) -> Command {
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../dev/fake_engine.py");
        let mut command = Command::new(if cfg!(windows) { "python" } else { "python3" });
        command.arg(script).args(["--mode", mode]);
        command
    }

    fn job(dir: &Path, files: usize) -> Job {
        Job {
            protocol: PROTOCOL,
            action: "fix",
            files: (1..=files)
                .map(|i| JobFile {
                    id: i.to_string(),
                    input: dir.join(format!("{i}.pdf")),
                    output: Some(dir.join(format!("out-{i}.pdf"))),
                    replace: None,
                })
                .collect(),
            lang: None,
            answers: None,
            report: None,
            page: None,
        }
    }

    #[test]
    fn events_are_parsed() {
        let file: Event = serde_json::from_str(
            r#"{"event":"file","id":"1","status":"improved","changed":true,"error":null,
                "failed_before":5,"failed_after":2,"fixed":["a"],"left":["b"],
                "needs_answers":true,"something_new":1}"#,
        )
        .unwrap();
        let Event::File(file) = file else {
            panic!("not a file event")
        };
        assert_eq!(file.status, Status::Improved);
        assert_eq!((file.failed_before, file.failed_after), (Some(5), Some(2)));
        assert!(file.changed && file.needs_answers);
        let review: Event =
            serde_json::from_str(r#"{"event":"file","id":"1","status":"ok","questions":3}"#)
                .unwrap();
        assert!(matches!(review, Event::File(f) if f.status == Status::Ok));
        let hello: Event = serde_json::from_str(
            r#"{"event":"hello","protocol":1,"version":"0.1.0","verapdf":null}"#,
        )
        .unwrap();
        assert!(matches!(hello, Event::Hello { verapdf: None, .. }));
        assert!(serde_json::from_str::<Event>(r#"{"event":"later"}"#).is_err());
        assert!(serde_json::from_str::<Event>("Traceback").is_err());
    }

    #[test]
    fn command_lines_are_split() {
        assert_eq!(
            split_command("uv run pdfremedy"),
            ["uv", "run", "pdfremedy"]
        );
        assert_eq!(
            split_command(r#""C:\Program Files\x.exe" --a='b c' """#),
            [r"C:\Program Files\x.exe", "--a=b c", ""]
        );
        assert!(split_command("  ").is_empty());
    }

    fn run(mode: &str, files: usize, cancel_after_start: bool) -> (Outcome, Vec<String>) {
        let dir = tempfile::tempdir().unwrap();
        let (engine, events) = Engine::start(fake(mode), &job(dir.path(), files)).unwrap();
        let mut seen = Vec::new();
        let canceller = engine.clone();
        let outcome = engine.run(events, |event| match event {
            Event::Start { id, .. } => {
                seen.push(format!("start {id}"));
                if cancel_after_start {
                    canceller.cancel();
                }
            }
            Event::File(f) => seen.push(format!("file {} {:?}", f.id, f.status)),
            _ => {}
        });
        (outcome, seen)
    }

    #[test]
    fn a_normal_job_ends_with_done() {
        let (outcome, seen) = run("normal", 2, false);
        assert_eq!(outcome, Outcome::Done { report: false });
        assert_eq!(seen.len(), 4, "{seen:?}");
    }

    #[test]
    fn closing_stdin_cancels() {
        let start = Instant::now();
        let (outcome, seen) = run("slow", 3, true);
        assert_eq!(outcome, Outcome::Cancelled);
        assert!(!seen.iter().any(|s| s.starts_with("file 3")), "{seen:?}");
        assert!(start.elapsed() < GRACE);
    }

    #[test]
    fn an_engine_that_ignores_cancel_is_killed() {
        let start = Instant::now();
        let (outcome, _) = run("stubborn", 1, true);
        assert_eq!(outcome, Outcome::Cancelled);
        assert!(start.elapsed() >= GRACE);
        assert!(start.elapsed() < GRACE * 3);
    }

    #[test]
    fn a_crash_is_an_error_with_the_end_of_stderr() {
        let (outcome, seen) = run("crash", 2, false);
        let Outcome::Failed { message, detail } = outcome else {
            panic!("expected a failure")
        };
        assert_eq!(message, "The engine stopped before it finished.");
        assert!(detail.ends_with("RuntimeError: fake crash"), "{detail}");
        assert!(detail.len() <= STDERR_KEPT);
        assert_eq!(seen, ["start 1"]);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn what_a_dead_engine_left_running_is_killed() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join("1.pdf"), "%PDF").unwrap();
        let (engine, events) = Engine::start(fake("orphan"), &job(dir.path(), 1)).unwrap();
        assert!(matches!(engine.run(events, |_| {}), Outcome::Failed { .. }));
        let pid = fs::read_to_string(dir.path().join("child.pid")).unwrap();
        let status = Path::new("/proc").join(pid).join("status");
        let gone = || fs::read_to_string(&status).map_or(true, |s| s.contains("State:\tZ"));
        for _ in 0..40 {
            if gone() {
                return;
            }
            thread::sleep(Duration::from_millis(50));
        }
        panic!("the child of the engine is still running");
    }

    #[test]
    fn an_error_event_ends_the_job() {
        let (outcome, _) = run("error", 1, false);
        assert!(matches!(outcome, Outcome::Failed { message, .. } if message == "No space left."));
    }

    #[test]
    fn a_missing_program_cannot_start() {
        let dir = tempfile::tempdir().unwrap();
        let command = Command::new(dir.path().join("nothing"));
        assert!(Engine::start(command, &job(dir.path(), 1)).is_err());
    }
}
