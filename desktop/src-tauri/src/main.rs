//! The desktop app (docs/decisions/0012-desktop-app.md). This side owns the files, the folders
//! and the engine process. The screen knows files by an id and never sends a path.

// no console window on Windows
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod answers;
mod engine;
mod files;
mod leftovers;
mod session;

use std::borrow::Cow;
use std::path::PathBuf;

use serde::Serialize;
use tauri::http::{header, Response, StatusCode};
use tauri::{
    AppHandle, CloseRequestApi, DragDropEvent, Emitter, Manager, RunEvent, State, Window,
    WindowEvent,
};
use tauri_plugin_dialog::{
    DialogExt, FilePath, MessageDialogButtons, MessageDialogKind, MessageDialogResult,
};
use tauri_plugin_opener::OpenerExt;

use crate::session::{Action, Added, Session, Snapshot, Step};

/// The custom protocol that serves the questions page, and nothing else.
const SCHEME: &str = "pdfreview";

/// Sent with that page on top of its own policy: sandboxed, and no network whatever it says.
const PAGE_POLICY: &str = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; \
     style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'";

type Reply<T> = Result<T, String>;

#[tauri::command]
fn snapshot(session: State<'_, Session>) -> Snapshot {
    session.lock().snapshot()
}

fn paths(chosen: Option<Vec<FilePath>>) -> Vec<PathBuf> {
    chosen
        .into_iter()
        .flatten()
        .filter_map(|p| p.into_path().ok())
        .collect()
}

fn dialog(app: &AppHandle) -> tauri_plugin_dialog::FileDialogBuilder<tauri::Wry> {
    let builder = app.dialog().file();
    match app.get_webview_window("main") {
        Some(window) => builder.set_parent(&window),
        None => builder,
    }
}

/// The answer to a question. Dropped without one, which the dialog plugin does when it
/// cannot show the dialog, it says so with None.
struct Said<F: FnOnce(Option<bool>)>(Option<F>);

impl<F: FnOnce(Option<bool>)> Said<F> {
    fn give(mut self, said: Option<bool>) {
        if let Some(then) = self.0.take() {
            then(said);
        }
    }
}

impl<F: FnOnce(Option<bool>)> Drop for Said<F> {
    fn drop(&mut self) {
        if let Some(then) = self.0.take() {
            then(None);
        }
    }
}

/// Asks about answers that are in no copy, without blocking. `then` gets true only for the
/// `discard` button: Enter, Escape and closing the dialog keep the answers.
fn ask(
    app: &AppHandle,
    before: &str,
    discard: &str,
    then: impl FnOnce(Option<bool>) + Send + 'static,
) {
    let mut builder = app
        .dialog()
        .message(format!(
            "You have answers that are not in the copies yet. If you {before}, they are lost."
        ))
        .title("Your answers are not applied yet")
        .kind(MessageDialogKind::Warning)
        // Enter presses the first button. Escape is Cancel, which on macOS needs that name.
        .buttons(MessageDialogButtons::YesNoCancelCustom(
            "Keep my answers".into(),
            discard.into(),
            "Cancel".into(),
        ));
    if let Some(window) = app.get_webview_window("main") {
        builder = builder.parent(&window);
    }
    let said = Said(Some(then));
    let discard = discard.to_string();
    builder.show_with_result(move |button| {
        said.give(Some(button == MessageDialogResult::Custom(discard)));
    });
}

/// True when the list may be cleared, or `removing` taken out of it, after asking if needed.
async fn may_discard(app: &AppHandle, removing: Option<&str>) -> Reply<bool> {
    let step = app.state::<Session>().lock().before_discard(removing)?;
    match step {
        Step::Go => Ok(true),
        Step::Wait => Ok(false),
        Step::Ask => {
            let (send, mut receive) = tauri::async_runtime::channel(1);
            ask(app, "clear the list", "Clear list", move |said| {
                let _ = send.try_send(said);
            });
            let said = receive.recv().await.flatten();
            let agreed = app.state::<Session>().lock().asked(said);
            if said.is_none() {
                return Err("The app could not ask you first, so your answers were kept.".into());
            }
            Ok(agreed)
        }
    }
}

fn on_close(window: &Window, api: &CloseRequestApi) {
    let app = window.app_handle();
    let step = app.state::<Session>().lock().close_requested();
    if step != Step::Go {
        api.prevent_close();
    }
    if step == Step::Ask {
        let window = window.clone();
        ask(app, "close the app", "Close anyway", move |said| {
            let session = window.state::<Session>();
            let mut state = session.lock();
            // a running job is cancelled first; the window closes when the engine stops
            let close_now = state.asked(said) && !state.close();
            drop(state);
            if close_now {
                let _ = window.destroy();
            }
        });
    }
}

// The dialog commands are async so that they run off the main thread, which the dialog needs.

#[tauri::command]
async fn choose_files(app: AppHandle) -> Reply<Option<Added>> {
    let chosen = paths(
        dialog(&app)
            .add_filter("PDF files", &["pdf", "PDF"])
            .blocking_pick_files(),
    );
    session::add(&app, chosen)
}

#[tauri::command]
async fn choose_folder(app: AppHandle) -> Reply<Option<Added>> {
    let chosen = paths(dialog(&app).blocking_pick_folders());
    session::add(&app, chosen)
}

#[tauri::command]
async fn choose_output(app: AppHandle) -> Reply<Snapshot> {
    app.state::<Session>().lock().check_output_open()?;
    let chosen = dialog(&app)
        .set_title("Save copies to")
        .blocking_pick_folder()
        .and_then(|p| p.into_path().ok());
    let session = app.state::<Session>();
    let mut state = session.lock();
    if let Some(folder) = chosen {
        state.set_output(folder)?;
    }
    Ok(state.snapshot())
}

#[tauri::command]
async fn remove_file(app: AppHandle, id: String) -> Reply<Snapshot> {
    let may = may_discard(&app, Some(&id)).await?;
    let session = app.state::<Session>();
    let mut state = session.lock();
    if may {
        state.remove(&id)?;
    }
    Ok(state.snapshot())
}

#[tauri::command]
async fn clear_list(app: AppHandle) -> Reply<Snapshot> {
    let may = may_discard(&app, None).await?;
    let session = app.state::<Session>();
    let mut state = session.lock();
    if may {
        state.clear()?;
    }
    Ok(state.snapshot())
}

#[tauri::command]
async fn start_fix(app: AppHandle, lang: Option<String>) -> Reply<Snapshot> {
    session::start(&app, Action::Fix(lang))
}

#[tauri::command]
async fn start_review(app: AppHandle) -> Reply<Snapshot> {
    session::start(&app, Action::Review)
}

#[tauri::command]
fn cancel(session: State<'_, Session>) -> Snapshot {
    let mut state = session.lock();
    state.cancel();
    state.snapshot()
}

#[tauri::command]
fn save_draft(session: State<'_, Session>, answers: String) -> Reply<()> {
    session.lock().draft = Some(answers::Answers::parse(&answers)?);
    Ok(())
}

#[tauri::command]
fn get_draft(session: State<'_, Session>) -> Option<answers::Answers> {
    session.lock().draft()
}

/// Returns false when there was no answer to apply.
#[tauri::command]
async fn apply_answers(app: AppHandle, answers: String) -> Reply<bool> {
    session::apply(&app, &answers)
}

fn open(app: &AppHandle, path: PathBuf) -> Reply<()> {
    app.opener()
        .open_path(path.to_string_lossy(), None::<&str>)
        .map_err(|e| format!("It could not be opened: {e}"))
}

#[tauri::command]
fn open_copy(app: AppHandle, id: String) -> Reply<()> {
    let path = app.state::<Session>().lock().copy_of(&id)?;
    open(&app, path)
}

#[tauri::command]
fn open_report(app: AppHandle, id: String) -> Reply<()> {
    let path = app.state::<Session>().lock().report_of(&id)?;
    open(&app, path)
}

#[tauri::command]
fn open_folder(app: AppHandle) -> Reply<()> {
    let path = app.state::<Session>().lock().output_folder()?;
    open(&app, path)
}

#[derive(Serialize, Clone)]
struct Dragging {
    over: bool,
}

fn on_drag(app: &AppHandle, event: &DragDropEvent) {
    match event {
        DragDropEvent::Enter { paths, .. } if !paths.is_empty() => {
            let _ = app.emit("drag", Dragging { over: true });
        }
        DragDropEvent::Leave => {
            let _ = app.emit("drag", Dragging { over: false });
        }
        DragDropEvent::Drop { paths, .. } => {
            let _ = app.emit("drag", Dragging { over: false });
            let (app, paths) = (app.clone(), paths.clone());
            // walking folders must not block the window
            std::thread::spawn(move || {
                let added = session::add(&app, paths).unwrap_or_else(|notice| {
                    let snapshot = app.state::<Session>().lock().snapshot();
                    Some(Added {
                        said: notice.clone(),
                        notice,
                        snapshot,
                    })
                });
                let _ = app.emit("added", added);
            });
        }
        _ => {}
    }
}

fn not_found() -> Response<Cow<'static, [u8]>> {
    let mut response = Response::new(Cow::Borrowed(&[][..]));
    *response.status_mut() = StatusCode::NOT_FOUND;
    response
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            let session = Session::new()?;
            {
                let mut state = session.lock();
                let paths = app.path();
                state.fallback = paths
                    .document_dir()
                    .ok()
                    .filter(|p| p.is_dir())
                    .or_else(|| paths.home_dir().ok());
                state.missing = session::engine_command(app.handle()).err();
            }
            app.manage(session);
            // after ours is locked, and without making the start wait
            std::thread::spawn(|| {
                leftovers::sweep(&std::env::temp_dir(), std::time::SystemTime::now())
            });
            Ok(())
        })
        .register_uri_scheme_protocol(SCHEME, |context, request| {
            let session = context.app_handle().state::<Session>();
            let page = session.lock().page(request.uri().path());
            let Some(body) = page.and_then(|path| std::fs::read(path).ok()) else {
                return not_found();
            };
            Response::builder()
                .header(header::CONTENT_TYPE, "text/html; charset=utf-8")
                .header(header::CONTENT_SECURITY_POLICY, PAGE_POLICY)
                .header(header::CACHE_CONTROL, "no-store")
                .body(Cow::Owned(body))
                .unwrap_or_else(|_| not_found())
        })
        .on_window_event(|window, event| match event {
            WindowEvent::DragDrop(drag) => on_drag(window.app_handle(), drag),
            WindowEvent::CloseRequested { api, .. } => on_close(window, api),
            _ => {}
        })
        .invoke_handler(tauri::generate_handler![
            snapshot,
            choose_files,
            choose_folder,
            remove_file,
            clear_list,
            choose_output,
            start_fix,
            cancel,
            start_review,
            save_draft,
            get_draft,
            apply_answers,
            open_copy,
            open_folder,
            open_report,
        ])
        .build(tauri::generate_context!())
        .expect("the app could not start");
    app.run(|app, event| {
        if let RunEvent::Exit = event {
            app.state::<Session>().lock().delete_temp();
        }
    });
}
