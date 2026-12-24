// The commands the screen may call. Each one also needs its `allow-…` entry in
// capabilities/main.json.
const COMMANDS: &[&str] = &[
    "snapshot",
    "choose_files",
    "choose_folder",
    "remove_file",
    "clear_list",
    "choose_output",
    "start_fix",
    "cancel",
    "start_review",
    "save_draft",
    "get_draft",
    "apply_answers",
    "open_copy",
    "open_folder",
    "open_report",
];

fn main() {
    // tauri-build wants the resource folders to exist. A later build step fills them before a
    // release; a debug build makes them and works with them empty.
    if std::env::var("PROFILE").as_deref() == Ok("debug") {
        for folder in ["../bundle/engine", "../bundle/verapdf"] {
            std::fs::create_dir_all(folder).expect("cannot create the bundle folders");
        }
    }
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("tauri build script failed");
}
