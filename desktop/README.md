# pdfremedy desktop app

The window around the `pdfremedy` engine, for people who do not use a terminal. The reasons and
the protocol between the two are in
[ADR 0012](../docs/decisions/0012-desktop-app.md).

- `src-tauri/`: the Rust side (Tauri 2). It owns the files, the output folder and the engine
  process. The screen knows files by an id and never sends a path.
- `ui/`: the screen, in plain HTML, CSS and JavaScript. There is no npm and no bundler.
- `dev/`: a fake engine and a screenshot script. Neither ships.
- `icon/`: the source of the icon.

## Run it in development

You need Rust 1.94 and the
[system libraries Tauri lists](https://v2.tauri.app/start/prerequisites/) (on Linux,
`webkit2gtk-4.1`).

A debug build takes the engine from `PDFREMEDY_ENGINE`, a command line. The app adds `engine`
to it.

```sh
cd desktop/src-tauri
PDFREMEDY_ENGINE="uv run --project /path/to/pdf-a11y pdfremedy" cargo run
```

Use an absolute path: the engine starts in a temporary folder. Quotes group words, and
backslashes are ordinary characters, so Windows paths work.

Without the real engine, use the fake one. It reads no PDF, and the result of each file depends
on its name (see the top of `dev/fake_engine.py`):

```sh
PDFREMEDY_ENGINE="python3 /path/to/pdf-a11y/desktop/dev/fake_engine.py" cargo run
```

To check files with veraPDF, set `PDFREMEDY_VERAPDF_HOME` to a folder with `java/` and
`verapdf-cli.jar`, or have veraPDF on `PATH`.

## Tests

```sh
cd desktop/src-tauri
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test            # needs python3 (python on Windows) for the fake engine
```

Screenshots of every screen with a fake backend, with checks for target size, contrast and
horizontal scrolling:

```sh
uv run --isolated --no-project --with playwright==1.61.0 \
    python desktop/dev/screenshots.py /tmp/shots
```

The questions page must not reach the app or the network. To check that in the real app, start a
web server on `127.0.0.1:8799`, run the app with the fake engine and `--mode probe`, fix a file
whose name contains `ask`, and press "Answer questions". The page lists what it could reach, and
the server must get no request.

## How it is built

The installers carry two folders from `desktop/bundle/`, which is not in git:

| Folder | Content |
| --- | --- |
| `bundle/engine/` | the engine made with PyInstaller, with `pdfremedy` (`pdfremedy.exe` on Windows) at its top |
| `bundle/verapdf/` | `java/` (the trimmed Java runtime) and `verapdf-cli.jar` |

Fill them first with `tools/build_bundle.py`. A debug build creates them empty, and a release
build stops when the engine, Java or the veraPDF jar is not there. Then:

```sh
cargo install tauri-cli --version 2.13.1 --locked
cd desktop/src-tauri
cargo tauri build
```

For an AppImage, set `LD_LIBRARY_PATH` to `desktop/bundle/verapdf/java/lib/server` (absolute path)
and `NO_STRIP=1` first. Without them linuxdeploy does not find Java's own library and stops.

A release build ignores `PDFREMEDY_ENGINE`.

To make the icons again after changing `icon/icon.svg`, run
`cargo tauri icon ../icon/icon.svg -o /tmp/icons` and copy the files that are in `icons/`.
