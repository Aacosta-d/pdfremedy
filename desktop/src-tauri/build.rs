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
    // tauri-build wants the resource folders to exist. tools/build_bundle.py fills them before
    // a release; a debug build makes them and works with them empty.
    if std::env::var("PROFILE").as_deref() == Ok("debug") {
        for folder in ["../bundle/engine", "../bundle/verapdf"] {
            std::fs::create_dir_all(folder).expect("cannot create the bundle folders");
        }
    } else {
        let windows = std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows");
        let exe = if windows { ".exe" } else { "" };
        for program in [
            format!("../bundle/engine/pdfremedy{exe}"),
            format!("../bundle/verapdf/java/bin/java{exe}"),
            "../bundle/verapdf/verapdf-cli.jar".to_string(),
        ] {
            assert!(
                std::path::Path::new(&program).is_file(),
                "{program} is missing: run tools/build_bundle.py before a release build"
            );
        }
    }
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("tauri build script failed");
}
