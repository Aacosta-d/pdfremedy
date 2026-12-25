//! The temp folder of a running app, and the removal of those that a dead app left behind.
//!
//! An app holds an exclusive lock on a file in its folder for as long as it lives. The system
//! releases the lock when the process ends, however it ends.

use std::fs::{self, File, OpenOptions};
use std::path::Path;
use std::time::{Duration, SystemTime};

pub const PREFIX: &str = "pdfremedy-app-";
const LOCK: &str = "lock";
/// A folder with no lock file is from an older version, or is being made right now.
const UNLOCKED_AGE: Duration = Duration::from_secs(7 * 24 * 60 * 60);

/// Locks `folder` as in use for as long as the returned file is open. None when the file
/// system cannot do that; the folder is then only removed as one without a lock file.
pub fn claim(folder: &Path) -> Option<File> {
    let new = folder.join("lock.new");
    let file = File::create(&new).ok()?;
    // it gets its name once it is locked, so nobody can find it unlocked
    let done = file.try_lock().is_ok() && fs::rename(&new, folder.join(LOCK)).is_ok();
    if !done {
        let _ = fs::remove_file(&new);
    }
    done.then_some(file)
}

/// True when `folder`, an entry of the temp folder, is what a dead app left there.
fn left_behind(folder: &Path, user: u32, now: SystemTime) -> bool {
    let named = folder
        .file_name()
        .is_some_and(|n| n.to_string_lossy().starts_with(PREFIX));
    // of the entry itself: a link to a folder is not a folder
    let Ok(meta) = fs::symlink_metadata(folder) else {
        return false;
    };
    if !named || !meta.is_dir() {
        return false;
    }
    #[cfg(unix)]
    if std::os::unix::fs::MetadataExt::uid(&meta) != user {
        return false;
    }
    #[cfg(not(unix))]
    let _ = user; // the temp folder is the person's own
    let lock = folder.join(LOCK);
    match fs::symlink_metadata(&lock) {
        Ok(found) => {
            found.is_file()
                && OpenOptions::new()
                    .read(true)
                    .write(true)
                    .open(&lock)
                    .is_ok_and(|file| file.try_lock().is_ok())
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => meta
            .modified()
            .ok()
            .and_then(|at| now.duration_since(at).ok())
            .is_some_and(|age| age > UNLOCKED_AGE),
        Err(_) => false,
    }
}

fn current_user() -> u32 {
    #[cfg(unix)]
    // SAFETY: geteuid takes no argument and cannot fail
    return unsafe { libc::geteuid() };
    #[cfg(not(unix))]
    0
}

/// Removes what dead apps left in `temp`. Errors are ignored: the next start tries again.
pub fn sweep(temp: &Path, now: SystemTime) {
    let user = current_user();
    let Ok(entries) = fs::read_dir(temp) else {
        return;
    };
    for entry in entries.flatten() {
        let folder = entry.path();
        if left_behind(&folder, user, now) {
            // does not follow links out of the folder
            let _ = fs::remove_dir_all(folder);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A folder in a private base, never in the real temp folder.
    fn folder(base: &Path, name: &str) -> std::path::PathBuf {
        let path = base.join(name);
        fs::create_dir_all(&path).unwrap();
        fs::write(path.join("answers.json"), "private").unwrap();
        path
    }

    /// The folder of an app that has ended.
    fn dead(base: &Path, name: &str) -> std::path::PathBuf {
        let path = folder(base, name);
        drop(claim(&path).unwrap());
        path
    }

    fn later() -> SystemTime {
        SystemTime::now() + UNLOCKED_AGE + Duration::from_secs(60)
    }

    #[test]
    fn the_folder_of_a_running_app_stays() {
        let base = tempfile::tempdir().unwrap();
        let path = folder(base.path(), "pdfremedy-app-running");
        let held = claim(&path).unwrap();
        sweep(base.path(), later());
        assert!(path.join("answers.json").is_file());
        drop(held);
        sweep(base.path(), SystemTime::now());
        assert!(!path.exists());
    }

    #[test]
    fn only_folders_with_our_name_go() {
        let base = tempfile::tempdir().unwrap();
        let ours = dead(base.path(), "pdfremedy-app-old");
        let others = [
            dead(base.path(), "pdfremedy-other"),
            dead(base.path(), "old-pdfremedy-app-x"),
        ];
        let file = base.path().join("pdfremedy-app-file");
        fs::write(&file, "x").unwrap();
        sweep(base.path(), later());
        assert!(!ours.exists());
        assert!(others.iter().all(|p| p.exists()));
        assert!(file.is_file());
    }

    #[test]
    fn a_folder_without_a_lock_file_goes_after_seven_days() {
        let base = tempfile::tempdir().unwrap();
        let path = folder(base.path(), "pdfremedy-app-unlocked");
        let now = SystemTime::now();
        sweep(base.path(), now + UNLOCKED_AGE - Duration::from_secs(60));
        assert!(path.exists());
        sweep(base.path(), later());
        assert!(!path.exists());
    }

    #[cfg(unix)]
    #[test]
    fn the_folder_of_another_user_stays() {
        let base = tempfile::tempdir().unwrap();
        let path = dead(base.path(), "pdfremedy-app-theirs");
        assert!(left_behind(&path, current_user(), later()));
        assert!(!left_behind(&path, current_user().wrapping_add(1), later()));
    }

    #[cfg(unix)]
    #[test]
    fn links_are_not_followed() {
        use std::os::unix::fs::symlink;
        let base = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        let target = dead(outside.path(), "pdfremedy-app-target");
        // a link with our name to a folder that would go
        let link = base.path().join("pdfremedy-app-link");
        symlink(&target, &link).unwrap();
        // a link inside a folder that goes
        let inside = dead(base.path(), "pdfremedy-app-inside");
        symlink(&target, inside.join("away")).unwrap();
        // a lock file that is a link
        let odd = folder(base.path(), "pdfremedy-app-odd");
        symlink(target.join(LOCK), odd.join(LOCK)).unwrap();
        sweep(base.path(), later());
        assert!(!inside.exists());
        assert!(link.is_symlink() && odd.exists());
        assert!(target.join("answers.json").is_file());
    }
}
